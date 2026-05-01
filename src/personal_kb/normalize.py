from __future__ import annotations

import hashlib
import json
import logging
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import AppPaths, Settings
from .db import Database
from .note_adapter import canonicalize_model_note, is_v3_structured_note
from .storage import item_paths, stable_id, write_json
from .utils import utc_now_iso
from .visual_extraction import VideoVisualExtractionService, VISUAL_RECOGNIZE_STAGE, VISUAL_SELECT_STAGE

logger = logging.getLogger(__name__)

BATCH_TOOL_DIR = "normalize_batches"
STAGE1_TEXT = "stage1_text"
STAGE2_MERGE = "stage2_merge"
PROMPT_PLACEHOLDER = "<在这里粘贴待整理材料全文>"


def _sanitize_source_text_for_prompt(text: str) -> str:
    return text.replace('"', "'")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class NormalizationService:
    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.visual = VideoVisualExtractionService(root=root, paths=paths, settings=settings, db=db)

    def normalize_items(self, items: list[dict[str, Any]], *, use_batch: bool = False) -> list[dict[str, Any]]:
        self._validate_config()
        results = self._collect_batch_updates()
        updated_final_item_ids = {
            str(row["item_id"])
            for row in results
            if row.get("item_id") and row.get("status") in {"normalized", "recovered"}
        }
        pending = self._pending_item_stages()

        stage1_requests: list[dict[str, Any]] = []
        visual_select_requests: list[dict[str, Any]] = []
        visual_recognize_requests: list[dict[str, Any]] = []
        stage2_requests: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            if item_id in updated_final_item_ids:
                continue
            existing = self.db.get_normalized_note(item_id)
            file_path = item_paths(self.paths, item_id).normalized_dir / "structured_note.json"
            if (
                existing
                and existing.get("status") == "succeeded"
                and file_path.exists()
                and is_v3_structured_note(existing.get("note_json"))
            ):
                results.append({"item_id": item_id, "status": "skipped", "reason": "already_normalized_v3"})
                continue

            recovered = self._recover_local_note_if_present(item_id, existing=existing)
            if recovered is not None:
                if item_id in pending:
                    self._remove_items_from_pending_manifests([item_id])
                results.append(
                    {
                        "item_id": item_id,
                        "status": "recovered",
                        "reason": "existing_local_v3_note",
                        "provider": recovered["provider"],
                        "model": recovered["model_name"],
                    }
                )
                continue

            if not use_batch:
                try:
                    if item_id in pending:
                        self._remove_items_from_pending_manifests([item_id])
                    note = self._normalize_item_sync(item)
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "normalized",
                            "provider": note["provider"],
                            "model": note["model_name"],
                            "schema_version": 3,
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.exception("normalize failed item_id=%s", item_id)
                    self._mark_item_failed(item_id, str(exc), provider="openai_compatible_chat")
                    results.append({"item_id": item_id, "status": "failed", "error": str(exc)})
                continue

            try:
                item_pending = pending.get(item_id, {})
                if item_pending:
                    for row in item_pending.values():
                        results.append(
                            {
                                "item_id": item_id,
                                "status": "submitted",
                                "stage": row["stage"],
                                "batch_id": row["batch_id"],
                                "reason": "pending_batch",
                            }
                        )
                    continue
                stage1_state = self._stage1_state(item)
                visual_state = self._visual_batch_state(item)
                queued_for_item = False
                if not stage1_state["ready"] and STAGE1_TEXT not in item_pending:
                    requests = self._build_stage1_batch_requests(item)
                    stage1_requests.extend(requests)
                    queued_for_item = queued_for_item or bool(requests)
                if not visual_state["ready"] and visual_state.get("stage") == VISUAL_SELECT_STAGE and VISUAL_SELECT_STAGE not in item_pending:
                    requests = list(visual_state.get("requests") or [])
                    visual_select_requests.extend(requests)
                    queued_for_item = queued_for_item or bool(requests)
                if (
                    not visual_state["ready"]
                    and visual_state.get("stage") == VISUAL_RECOGNIZE_STAGE
                    and VISUAL_RECOGNIZE_STAGE not in item_pending
                ):
                    requests = list(visual_state.get("requests") or [])
                    visual_recognize_requests.extend(requests)
                    queued_for_item = queued_for_item or bool(requests)
                if stage1_state["ready"] and visual_state["ready"] and STAGE2_MERGE not in item_pending:
                    stage2 = self._build_stage2_batch_request(item, stage1_state=stage1_state, visual_state=self._visual_state(item))
                    stage2_requests.append(stage2)
                    queued_for_item = True
                if not queued_for_item and (not stage1_state["ready"] or not visual_state["ready"]):
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "blocked",
                            "stage": visual_state.get("stage") or STAGE1_TEXT,
                            "reason": visual_state.get("status") if not visual_state["ready"] else stage1_state.get("status"),
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                logger.exception("normalize batch preparation failed item_id=%s", item_id)
                self._mark_item_failed(item_id, str(exc), provider="dashscope_batch_file")
                results.append({"item_id": item_id, "status": "failed", "error": str(exc)})

        if stage1_requests:
            batch_id, _manifest = self._submit_batch_requests(
                requests=stage1_requests,
                stage=STAGE1_TEXT,
                model=self.settings.llm_model,
            )
            submitted_items = sorted({str(request["item_id"]) for request in stage1_requests})
            for item_id in submitted_items:
                results.append(
                    {
                        "item_id": item_id,
                        "status": "submitted",
                        "stage": STAGE1_TEXT,
                        "batch_id": batch_id,
                        "model": self.settings.llm_model,
                        "provider": "dashscope_batch_file",
                    }
                )
        if stage2_requests:
            batch_id, _manifest = self._submit_batch_requests(
                requests=stage2_requests,
                stage=STAGE2_MERGE,
                model=self.settings.llm_model,
            )
            for request in stage2_requests:
                results.append(
                    {
                        "item_id": str(request["item_id"]),
                        "status": "submitted",
                        "stage": STAGE2_MERGE,
                        "batch_id": batch_id,
                        "model": self.settings.llm_model,
                        "provider": "dashscope_batch_file",
                    }
                )
        if visual_select_requests:
            batch_id, _manifest = self._submit_batch_requests(
                requests=visual_select_requests,
                stage=VISUAL_SELECT_STAGE,
                model=self.settings.visual_frame_selection_model,
            )
            submitted_items = sorted({str(request["item_id"]) for request in visual_select_requests})
            for item_id in submitted_items:
                results.append(
                    {
                        "item_id": item_id,
                        "status": "submitted",
                        "stage": VISUAL_SELECT_STAGE,
                        "batch_id": batch_id,
                        "model": self.settings.visual_frame_selection_model,
                        "provider": "dashscope_batch_file",
                    }
                )
        if visual_recognize_requests:
            batch_id, _manifest = self._submit_batch_requests(
                requests=visual_recognize_requests,
                stage=VISUAL_RECOGNIZE_STAGE,
                model=self.settings.visual_vision_model,
            )
            submitted_items = sorted({str(request["item_id"]) for request in visual_recognize_requests})
            for item_id in submitted_items:
                results.append(
                    {
                        "item_id": item_id,
                        "status": "submitted",
                        "stage": VISUAL_RECOGNIZE_STAGE,
                        "batch_id": batch_id,
                        "model": self.settings.visual_vision_model,
                        "provider": "dashscope_batch_file",
                    }
                )
        return results

    def _normalize_item_sync(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        input_path = self._normalize_input_path(item_id)
        source_text = _sanitize_source_text_for_prompt(input_path.read_text(encoding="utf-8"))
        chunks = self._split_text(source_text)
        stage1_notes: list[dict[str, Any]] = []
        stage1_dir = self._stage1_dir(item_id)
        if stage1_dir.exists():
            shutil.rmtree(stage1_dir)
        stage1_dir.mkdir(parents=True, exist_ok=True)
        for index, chunk_text in enumerate(chunks, start=1):
            prompt_text, prompt_meta = self._build_stage1_prompt(
                item=item,
                input_path=input_path,
                chunk_text=chunk_text,
                chunk_index=index,
                chunk_count=len(chunks),
            )
            logger.info(
                "normalize stage1 sync item_id=%s chunk=%s/%s chars=%s sha256=%s",
                item_id,
                index,
                len(chunks),
                prompt_meta["prompt_chars"],
                prompt_meta["prompt_sha256"],
            )
            response_payload = self._chat_completion(prompt_text, model=self.settings.llm_model)
            content = self._message_content(response_payload)
            output_path = self._stage1_chunk_path(item_id, index)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(content.strip() + "\n", encoding="utf-8")
            self._upsert_stage_run(
                item_id=item_id,
                stage=STAGE1_TEXT,
                status="succeeded",
                model=self.settings.llm_model,
                input_hash=prompt_meta["prompt_sha256"],
                output_path=output_path,
                usage_json=response_payload.get("usage") or {},
                metadata_json=prompt_meta,
            )
            stage1_notes.append({"chunk_index": index, "path": output_path, "content": content})

        self._write_stage1_manifest(
            item_id=item_id,
            input_path=input_path,
            input_hash=_sha256_text(source_text),
            chunk_count=len(chunks),
        )
        visual_state = self._ensure_visual_state(item)
        return self._run_stage2_sync(item, stage1_notes=stage1_notes, visual_state=visual_state)

    def _run_stage2_sync(
        self,
        item: dict[str, Any],
        *,
        stage1_notes: list[dict[str, Any]],
        visual_state: dict[str, Any],
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        prompt_text, prompt_meta = self._build_stage2_prompt(
            item=item,
            stage1_notes=stage1_notes,
            visual_state=visual_state,
        )
        logger.info(
            "normalize stage2 sync item_id=%s source=%s chars=%s sha256=%s",
            item_id,
            prompt_meta["prompt_source"],
            prompt_meta["prompt_chars"],
            prompt_meta["prompt_sha256"],
        )
        response_payload = self._chat_completion(prompt_text, model=self.settings.llm_model)
        generated_at = utc_now_iso()
        try:
            content = self._message_content(response_payload)
            canonical = canonicalize_model_note(content, item=item, generated_at=generated_at)
            if not is_v3_structured_note(canonical):
                raise ValueError("normalize stage2 did not produce schema_version 3")
        except Exception as exc:  # noqa: BLE001
            self._write_failed_raw_output(
                item_id=item_id,
                raw_payload={
                    "provider": "openai_compatible_chat",
                    "model": self.settings.llm_model,
                    "generated_at": generated_at,
                    "stage": STAGE2_MERGE,
                    "request_metadata": prompt_meta,
                    "response_payload": response_payload,
                    "error": str(exc),
                },
            )
            self._upsert_stage_run(
                item_id=item_id,
                stage=STAGE2_MERGE,
                status="failed",
                model=self.settings.llm_model,
                input_hash=prompt_meta["prompt_sha256"],
                output_path=None,
                usage_json=response_payload.get("usage") or {},
                metadata_json=prompt_meta,
                error_text=str(exc),
            )
            raise
        note = self._persist_normalized_note(
            item_id=item_id,
            canonical=canonical,
            raw_payload={
                "provider": "openai_compatible_chat",
                "model": self.settings.llm_model,
                "generated_at": generated_at,
                "stage": STAGE2_MERGE,
                "request_metadata": prompt_meta,
                "response_payload": response_payload,
                "visual_state": self._public_visual_state(visual_state),
            },
            provider="openai_compatible_chat",
            model_name=self.settings.llm_model,
            generated_at=generated_at,
            model_note_text=content,
        )
        self._upsert_stage_run(
            item_id=item_id,
            stage=STAGE2_MERGE,
            status="succeeded",
            model=self.settings.llm_model,
            input_hash=prompt_meta["prompt_sha256"],
            output_path=item_paths(self.paths, item_id).normalized_dir / "model_note.md",
            usage_json=response_payload.get("usage") or {},
            metadata_json=prompt_meta,
        )
        return note

    def delete_notes(self, item_ids: list[str]) -> dict[str, Any]:
        removed = 0
        for item_id in item_ids:
            paths = item_paths(self.paths, item_id)
            for name in ["structured_note.json", "raw_model_output.json", "model_note.md"]:
                target = paths.normalized_dir / name
                if target.exists():
                    target.unlink()
            stage1_dir = self._stage1_dir(item_id)
            if stage1_dir.exists():
                shutil.rmtree(stage1_dir)
            self.db.delete_normalize_stage_runs(item_id)
            if self.db.get_normalized_note(item_id):
                self.db.delete_normalized_note(item_id)
                removed += 1
        self._remove_items_from_pending_manifests(item_ids)
        return {"status": "deleted", "item_ids": item_ids, "count": removed}

    def _submit_batch_requests(self, *, requests: list[dict[str, Any]], stage: str, model: str) -> tuple[str, Path]:
        batch_root = self._batch_root()
        batch_root.mkdir(parents=True, exist_ok=True)
        submitted_at = utc_now_iso()
        batch_request_id = stable_id("batchreq", f"{submitted_at}:{stage}:{len(requests)}", length=24)
        request_file = batch_root / f"{batch_request_id}.jsonl"
        manifest_file = batch_root / f"{batch_request_id}.json"

        try:
            with request_file.open("w", encoding="utf-8") as handle:
                for request in requests:
                    custom_id = str(request["custom_id"])
                    body = request.get("body")
                    if not isinstance(body, dict):
                        prompt_text = str(request["prompt_text"])
                        body = {
                            "model": model,
                            "messages": [{"role": "user", "content": prompt_text}],
                            "temperature": self.settings.llm_temperature,
                            "enable_thinking": False,
                        }
                    handle.write(
                        json.dumps(
                            {
                                "custom_id": custom_id,
                                "method": "POST",
                                "url": "/v1/chat/completions",
                                "body": body,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
        except Exception:
            request_file.unlink(missing_ok=True)
            raise

        input_file_id = self._upload_batch_file(request_file)
        batch_payload = self._create_batch(input_file_id)
        batch_id = str(batch_payload["id"])
        manifest = {
            "schema_version": 3,
            "stage": stage,
            "batch_id": batch_id,
            "request_file": str(request_file),
            "input_file_id": input_file_id,
            "submitted_at": submitted_at,
            "model": model,
            "status": str(batch_payload.get("status") or "submitted"),
            "items": [
                {
                    "custom_id": str(request["custom_id"]),
                    "item_id": str(request["item_id"]),
                    "title": str(request.get("title") or ""),
                    "chunk_index": request.get("chunk_index"),
                    "chunk_count": request.get("chunk_count"),
                    "input_hash": str(request["input_hash"]),
                    "output_path": str(request["output_path"]),
                    "prompt_meta": request.get("prompt_meta") or {},
                }
                for request in requests
            ],
        }
        write_json(manifest_file, manifest)
        item_ids = sorted({str(request["item_id"]) for request in requests})
        for item_id in item_ids:
            self.db.upsert_normalized_note(
                {
                    "note_id": stable_id("note", item_id),
                    "item_id": item_id,
                    "provider": "dashscope_batch_file",
                    "model_name": model,
                    "status": "submitted",
                    "note_json": {"stage": stage, "batch_id": batch_id},
                    "generated_at": submitted_at,
                    "updated_at": submitted_at,
                    "error_text": None,
                }
            )
        for request in requests:
            self._upsert_stage_run(
                item_id=str(request["item_id"]),
                stage=stage,
                status="submitted",
                model=model,
                batch_id=batch_id,
                input_hash=str(request["input_hash"]),
                output_path=Path(str(request["output_path"])),
                usage_json={},
                metadata_json=request.get("prompt_meta") or {},
            )
        return batch_id, manifest_file

    def _collect_batch_updates(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for manifest_path in sorted(self._batch_root().glob("*.json")):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            batch_id = str(manifest["batch_id"])
            batch_payload = self._get_batch(batch_id)
            self._log_batch_payload("collect", batch_id, batch_payload)
            status = str(batch_payload.get("status") or "")
            if status in {"validating", "in_progress", "finalizing"}:
                updated = dict(manifest)
                updated["status"] = status
                write_json(manifest_path, updated)
                continue
            if status == "completed":
                results.extend(self._process_completed_batch(manifest_path, manifest, batch_payload))
                continue
            if status in {"failed", "cancelled", "cancelling", "expired"}:
                results.extend(self._process_failed_batch(manifest_path, manifest, batch_payload))
                continue
        return results

    def _process_completed_batch(
        self,
        manifest_path: Path,
        manifest: dict[str, Any],
        batch_payload: dict[str, Any],
    ) -> list[dict[str, Any]]:
        stage = str(manifest.get("stage") or STAGE2_MERGE)
        if stage == STAGE1_TEXT:
            results = self._process_completed_stage1_batch(manifest, batch_payload)
        elif stage == VISUAL_SELECT_STAGE:
            results = self._process_completed_visual_select_batch(manifest, batch_payload)
        elif stage == VISUAL_RECOGNIZE_STAGE:
            results = self._process_completed_visual_recognize_batch(manifest, batch_payload)
        elif stage == STAGE2_MERGE:
            results = self._process_completed_stage2_batch(manifest, batch_payload)
        else:
            results = self._process_failed_manifest_items(manifest, f"unknown normalize batch stage: {stage}")
        manifest_path.rename(self._completed_manifest_path(manifest_path.name))
        return results

    def _process_completed_stage1_batch(self, manifest: dict[str, Any], batch_payload: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        output_file_id = batch_payload.get("output_file_id")
        error_file_id = batch_payload.get("error_file_id")
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        if output_file_id:
            for payload in self._iter_batch_output_payloads(str(output_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request:
                    continue
                processed.add(custom_id)
                item_id = str(request["item_id"])
                try:
                    content = self._message_content(payload["response"]["body"])
                    output_path = Path(str(request["output_path"]))
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text(content.strip() + "\n", encoding="utf-8")
                    self._upsert_stage_run(
                        item_id=item_id,
                        stage=STAGE1_TEXT,
                        status="succeeded",
                        model=str(manifest.get("model") or self.settings.llm_model),
                        batch_id=str(manifest["batch_id"]),
                        input_hash=str(request["input_hash"]),
                        output_path=output_path,
                        usage_json=((payload.get("response") or {}).get("body") or {}).get("usage") or {},
                        metadata_json=request.get("prompt_meta") or {},
                    )
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "stage_completed",
                            "stage": STAGE1_TEXT,
                            "chunk_index": request.get("chunk_index"),
                            "batch_id": manifest["batch_id"],
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.exception("failed to process normalize stage1 output item_id=%s", item_id)
                    self._mark_stage_failed(item_id, STAGE1_TEXT, str(exc), request=request, manifest=manifest, payload=payload)
                    results.append({"item_id": item_id, "status": "failed", "stage": STAGE1_TEXT, "error": str(exc), "batch_id": manifest["batch_id"]})
        if error_file_id:
            for payload in self._iter_batch_output_payloads(str(error_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request or custom_id in processed:
                    continue
                error_text = json.dumps(payload.get("error"), ensure_ascii=False)
                item_id = str(request["item_id"])
                self._mark_stage_failed(item_id, STAGE1_TEXT, error_text, request=request, manifest=manifest, payload=payload)
                results.append({"item_id": item_id, "status": "failed", "stage": STAGE1_TEXT, "error": error_text, "batch_id": manifest["batch_id"]})
        self._write_ready_stage1_manifests(manifest)
        return results

    def _process_completed_visual_select_batch(self, manifest: dict[str, Any], batch_payload: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        output_file_id = batch_payload.get("output_file_id")
        error_file_id = batch_payload.get("error_file_id")
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        touched_items: set[str] = set()
        if output_file_id:
            for payload in self._iter_batch_output_payloads(str(output_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request:
                    continue
                processed.add(custom_id)
                item_id = str(request["item_id"])
                touched_items.add(item_id)
                try:
                    response_body = payload["response"]["body"]
                    self.visual.process_frame_selection_batch_output(request=request, response_body=response_body)
                    self._upsert_stage_run(
                        item_id=item_id,
                        stage=VISUAL_SELECT_STAGE,
                        status="succeeded",
                        model=str(manifest.get("model") or self.settings.visual_frame_selection_model),
                        batch_id=str(manifest["batch_id"]),
                        input_hash=str(request["input_hash"]),
                        output_path=Path(str(request["output_path"])),
                        usage_json=response_body.get("usage") or {},
                        metadata_json=request.get("prompt_meta") or {},
                    )
                    results.append({"item_id": item_id, "status": "stage_completed", "stage": VISUAL_SELECT_STAGE, "batch_id": manifest["batch_id"]})
                except Exception as exc:  # noqa: BLE001
                    logger.exception("failed to process visual selection output item_id=%s", item_id)
                    self._mark_stage_failed(item_id, VISUAL_SELECT_STAGE, str(exc), request=request, manifest=manifest, payload=payload)
                    results.append({"item_id": item_id, "status": "failed", "stage": VISUAL_SELECT_STAGE, "error": str(exc), "batch_id": manifest["batch_id"]})
        if error_file_id:
            for payload in self._iter_batch_output_payloads(str(error_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request or custom_id in processed:
                    continue
                item_id = str(request["item_id"])
                error_text = json.dumps(payload.get("error"), ensure_ascii=False)
                self._mark_stage_failed(item_id, VISUAL_SELECT_STAGE, error_text, request=request, manifest=manifest, payload=payload)
                results.append({"item_id": item_id, "status": "failed", "stage": VISUAL_SELECT_STAGE, "error": error_text, "batch_id": manifest["batch_id"]})
        for item_id in touched_items:
            self.visual.finalize_frame_selection_if_ready(item_id)
        return results

    def _process_completed_visual_recognize_batch(self, manifest: dict[str, Any], batch_payload: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        output_file_id = batch_payload.get("output_file_id")
        error_file_id = batch_payload.get("error_file_id")
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        touched_items: set[str] = set()
        if output_file_id:
            for payload in self._iter_batch_output_payloads(str(output_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request:
                    continue
                processed.add(custom_id)
                item_id = str(request["item_id"])
                touched_items.add(item_id)
                try:
                    response_body = payload["response"]["body"]
                    self.visual.process_vision_recognition_batch_output(request=request, response_body=response_body)
                    self._upsert_stage_run(
                        item_id=item_id,
                        stage=VISUAL_RECOGNIZE_STAGE,
                        status="succeeded",
                        model=str(manifest.get("model") or self.settings.visual_vision_model),
                        batch_id=str(manifest["batch_id"]),
                        input_hash=str(request["input_hash"]),
                        output_path=Path(str(request["output_path"])),
                        usage_json=response_body.get("usage") or {},
                        metadata_json=request.get("prompt_meta") or {},
                    )
                    results.append({"item_id": item_id, "status": "stage_completed", "stage": VISUAL_RECOGNIZE_STAGE, "batch_id": manifest["batch_id"]})
                except Exception as exc:  # noqa: BLE001
                    logger.exception("failed to process visual recognition output item_id=%s", item_id)
                    self._mark_stage_failed(item_id, VISUAL_RECOGNIZE_STAGE, str(exc), request=request, manifest=manifest, payload=payload)
                    results.append({"item_id": item_id, "status": "failed", "stage": VISUAL_RECOGNIZE_STAGE, "error": str(exc), "batch_id": manifest["batch_id"]})
        if error_file_id:
            for payload in self._iter_batch_output_payloads(str(error_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request or custom_id in processed:
                    continue
                item_id = str(request["item_id"])
                error_text = json.dumps(payload.get("error"), ensure_ascii=False)
                self._mark_stage_failed(item_id, VISUAL_RECOGNIZE_STAGE, error_text, request=request, manifest=manifest, payload=payload)
                results.append({"item_id": item_id, "status": "failed", "stage": VISUAL_RECOGNIZE_STAGE, "error": error_text, "batch_id": manifest["batch_id"]})
        for item_id in touched_items:
            self.visual.finalize_vision_notes_if_ready(item_id)
        return results

    def _process_completed_stage2_batch(self, manifest: dict[str, Any], batch_payload: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        output_file_id = batch_payload.get("output_file_id")
        error_file_id = batch_payload.get("error_file_id")
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        if output_file_id:
            for payload in self._iter_batch_output_payloads(str(output_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request:
                    continue
                processed.add(custom_id)
                item_id = str(request["item_id"])
                try:
                    content = self._message_content(payload["response"]["body"])
                    item = self.db.get_item(item_id)
                    if not item:
                        continue
                    generated_at = utc_now_iso()
                    canonical = canonicalize_model_note(content, item=item, generated_at=generated_at)
                    if not is_v3_structured_note(canonical):
                        raise ValueError("normalize stage2 did not produce schema_version 3")
                    self._persist_normalized_note(
                        item_id=item_id,
                        canonical=canonical,
                        raw_payload={
                            "provider": "dashscope_batch_file",
                            "model": str(manifest.get("model") or self.settings.llm_model),
                            "generated_at": generated_at,
                            "stage": STAGE2_MERGE,
                            "batch_id": manifest["batch_id"],
                            "request_metadata": request.get("prompt_meta") or {},
                            "response_payload": payload,
                        },
                        provider="dashscope_batch_file",
                        model_name=str(manifest.get("model") or self.settings.llm_model),
                        generated_at=generated_at,
                        model_note_text=content,
                    )
                    self._upsert_stage_run(
                        item_id=item_id,
                        stage=STAGE2_MERGE,
                        status="succeeded",
                        model=str(manifest.get("model") or self.settings.llm_model),
                        batch_id=str(manifest["batch_id"]),
                        input_hash=str(request["input_hash"]),
                        output_path=item_paths(self.paths, item_id).normalized_dir / "model_note.md",
                        usage_json=((payload.get("response") or {}).get("body") or {}).get("usage") or {},
                        metadata_json=request.get("prompt_meta") or {},
                    )
                    results.append({"item_id": item_id, "status": "normalized", "stage": STAGE2_MERGE, "batch_id": manifest["batch_id"]})
                except Exception as exc:  # noqa: BLE001
                    logger.exception("failed to process normalize stage2 output item_id=%s", item_id)
                    self._write_failed_raw_output(
                        item_id=item_id,
                        raw_payload={
                            "provider": "dashscope_batch_file",
                            "model": str(manifest.get("model") or self.settings.llm_model),
                            "generated_at": utc_now_iso(),
                            "stage": STAGE2_MERGE,
                            "batch_id": manifest["batch_id"],
                            "response_payload": payload,
                            "error": str(exc),
                        },
                    )
                    self._mark_stage_failed(item_id, STAGE2_MERGE, str(exc), request=request, manifest=manifest, payload=payload)
                    results.append({"item_id": item_id, "status": "failed", "stage": STAGE2_MERGE, "error": str(exc), "batch_id": manifest["batch_id"]})
        if error_file_id:
            for payload in self._iter_batch_output_payloads(str(error_file_id)):
                custom_id = str(payload.get("custom_id") or "")
                request = request_by_id.get(custom_id)
                if not request or custom_id in processed:
                    continue
                item_id = str(request["item_id"])
                error_text = json.dumps(payload.get("error"), ensure_ascii=False)
                self._mark_stage_failed(item_id, STAGE2_MERGE, error_text, request=request, manifest=manifest, payload=payload)
                results.append({"item_id": item_id, "status": "failed", "stage": STAGE2_MERGE, "error": error_text, "batch_id": manifest["batch_id"]})
        return results

    def _process_failed_batch(self, manifest_path: Path, manifest: dict[str, Any], batch_payload: dict[str, Any]) -> list[dict[str, Any]]:
        error_text = json.dumps(batch_payload, ensure_ascii=False)
        results = self._process_failed_manifest_items(manifest, error_text)
        manifest_path.rename(self._completed_manifest_path(manifest_path.name))
        return results

    def _process_failed_manifest_items(self, manifest: dict[str, Any], error_text: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for item in manifest.get("items", []):
            item_id = str(item["item_id"])
            self._mark_stage_failed(item_id, str(manifest.get("stage") or STAGE2_MERGE), error_text, request=item, manifest=manifest, payload={})
            results.append(
                {
                    "item_id": item_id,
                    "status": "failed",
                    "stage": str(manifest.get("stage") or STAGE2_MERGE),
                    "error": error_text,
                    "batch_id": manifest.get("batch_id"),
                }
            )
        return results

    def _pending_item_stages(self) -> dict[str, dict[str, dict[str, Any]]]:
        mapping: dict[str, dict[str, dict[str, Any]]] = {}
        for manifest_path in sorted(self._batch_root().glob("*.json")):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            batch_id = str(manifest["batch_id"])
            stage = str(manifest.get("stage") or STAGE2_MERGE)
            for item in manifest.get("items", []):
                item_id = str(item["item_id"])
                mapping.setdefault(item_id, {})[stage] = {
                    "stage": stage,
                    "batch_id": batch_id,
                    "manifest_path": str(manifest_path),
                    "items": manifest.get("items", []),
                }
        return mapping

    def _pending_item_batches(self) -> dict[str, dict[str, Any]]:
        """Compatibility helper for older tests and maintenance scripts.

        The real V3 scheduler tracks pending work by item and stage, because a
        single item can have independent stage1 text and visual batches.
        """
        mapping: dict[str, dict[str, Any]] = {}
        for item_id, stages in self._pending_item_stages().items():
            if stages:
                mapping[item_id] = next(iter(stages.values()))
        return mapping

    def _remove_items_from_pending_manifests(self, item_ids: list[str]) -> None:
        drop_ids = {str(item_id) for item_id in item_ids}
        for manifest_path in sorted(self._batch_root().glob("*.json")):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            kept_items = [item for item in manifest.get("items", []) if str(item["item_id"]) not in drop_ids]
            if len(kept_items) == len(manifest.get("items", [])):
                continue
            if not kept_items:
                manifest_path.unlink(missing_ok=True)
                continue
            manifest["items"] = kept_items
            write_json(manifest_path, manifest)

    def _mark_item_failed(self, item_id: str, error_text: str, *, provider: str) -> None:
        generated_at = utc_now_iso()
        self.db.upsert_normalized_note(
            {
                "note_id": stable_id("note", item_id),
                "item_id": item_id,
                "provider": provider,
                "model_name": self.settings.llm_model,
                "status": "failed",
                "note_json": {},
                "generated_at": generated_at,
                "updated_at": generated_at,
                "error_text": error_text,
            }
        )

    def _mark_stage_failed(
        self,
        item_id: str,
        stage: str,
        error_text: str,
        *,
        request: dict[str, Any],
        manifest: dict[str, Any],
        payload: dict[str, Any],
    ) -> None:
        self._upsert_stage_run(
            item_id=item_id,
            stage=stage,
            status="failed",
            model=str(manifest.get("model") or self.settings.llm_model),
            batch_id=str(manifest.get("batch_id") or ""),
            input_hash=str(request.get("input_hash") or ""),
            output_path=Path(str(request["output_path"])) if request.get("output_path") else None,
            usage_json=((payload.get("response") or {}).get("body") or {}).get("usage") or {},
            metadata_json=request.get("prompt_meta") or {},
            error_text=error_text,
        )
        self._mark_item_failed(item_id, error_text, provider="dashscope_batch_file")

    def _persist_normalized_note(
        self,
        *,
        item_id: str,
        canonical: dict[str, Any],
        raw_payload: dict[str, Any],
        provider: str,
        model_name: str,
        generated_at: str,
        model_note_text: str | None = None,
    ) -> dict[str, Any]:
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        write_json(paths.normalized_dir / "structured_note.json", canonical)
        write_json(paths.normalized_dir / "raw_model_output.json", raw_payload)
        if model_note_text is not None:
            (paths.normalized_dir / "model_note.md").write_text(model_note_text.strip() + "\n", encoding="utf-8")
        note = {
            "note_id": stable_id("note", item_id),
            "item_id": item_id,
            "provider": provider,
            "model_name": model_name,
            "status": "succeeded",
            "note_json": canonical,
            "generated_at": generated_at,
            "updated_at": generated_at,
            "error_text": None,
        }
        self.db.upsert_normalized_note(note)
        return note

    def _write_failed_raw_output(self, *, item_id: str, raw_payload: dict[str, Any]) -> None:
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        write_json(paths.normalized_dir / "raw_model_output.json", raw_payload)

    def _recover_local_note_if_present(self, item_id: str, *, existing: dict[str, Any] | None) -> dict[str, Any] | None:
        paths = item_paths(self.paths, item_id)
        structured_path = paths.normalized_dir / "structured_note.json"
        if not structured_path.exists():
            return None
        try:
            canonical = json.loads(structured_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("normalize local recovery skipped invalid structured note item_id=%s", item_id)
            return None
        if not is_v3_structured_note(canonical):
            logger.info("normalize local recovery skipped non-v3 note item_id=%s", item_id)
            return None
        raw_payload = self._read_raw_payload(paths.normalized_dir / "raw_model_output.json")
        provider = str(raw_payload.get("provider") or (existing or {}).get("provider") or "local_recovery")
        model_name = str(raw_payload.get("model") or raw_payload.get("model_name") or (existing or {}).get("model_name") or self.settings.llm_model)
        generated_at = str(raw_payload.get("generated_at") or (existing or {}).get("generated_at") or utc_now_iso())
        if not raw_payload:
            raw_payload = {"provider": provider, "model": model_name, "generated_at": generated_at, "recovered_from_disk": True}
        logger.info("normalize recovered local v3 note item_id=%s provider=%s model=%s", item_id, provider, model_name)
        return self._persist_normalized_note(
            item_id=item_id,
            canonical=canonical,
            raw_payload=raw_payload,
            provider=provider,
            model_name=model_name,
            generated_at=generated_at,
        )

    def _read_raw_payload(self, raw_path: Path) -> dict[str, Any]:
        if not raw_path.exists():
            return {}
        try:
            payload = json.loads(raw_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except json.JSONDecodeError:
            logger.warning("normalize ignored invalid raw model output path=%s", raw_path)
            return {}

    def _build_stage1_batch_requests(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        item_id = str(item["item_id"])
        input_path = self._normalize_input_path(item_id)
        source_text = _sanitize_source_text_for_prompt(input_path.read_text(encoding="utf-8"))
        chunks = self._split_text(source_text)
        stage1_dir = self._stage1_dir(item_id)
        if stage1_dir.exists():
            shutil.rmtree(stage1_dir)
        stage1_dir.mkdir(parents=True, exist_ok=True)
        self._write_stage1_manifest(
            item_id=item_id,
            input_path=input_path,
            input_hash=_sha256_text(source_text),
            chunk_count=len(chunks),
        )
        requests: list[dict[str, Any]] = []
        for index, chunk_text in enumerate(chunks, start=1):
            prompt_text, prompt_meta = self._build_stage1_prompt(
                item=item,
                input_path=input_path,
                chunk_text=chunk_text,
                chunk_index=index,
                chunk_count=len(chunks),
            )
            output_path = self._stage1_chunk_path(item_id, index)
            requests.append(
                {
                    "custom_id": f"{item_id}::{STAGE1_TEXT}::{index:04d}",
                    "item_id": item_id,
                    "title": str(item.get("title") or ""),
                    "chunk_index": index,
                    "chunk_count": len(chunks),
                    "prompt_text": prompt_text,
                    "prompt_meta": prompt_meta,
                    "input_hash": prompt_meta["prompt_sha256"],
                    "output_path": output_path,
                }
            )
        return requests

    def _build_stage2_batch_request(
        self,
        item: dict[str, Any],
        *,
        stage1_state: dict[str, Any],
        visual_state: dict[str, Any],
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        stage1_notes = self._read_stage1_notes(item_id)
        prompt_text, prompt_meta = self._build_stage2_prompt(
            item=item,
            stage1_notes=stage1_notes,
            visual_state=visual_state,
        )
        output_path = item_paths(self.paths, item_id).normalized_dir / "model_note.md"
        return {
            "custom_id": f"{item_id}::{STAGE2_MERGE}",
            "item_id": item_id,
            "title": str(item.get("title") or ""),
            "chunk_index": None,
            "chunk_count": stage1_state.get("chunk_count"),
            "prompt_text": prompt_text,
            "prompt_meta": prompt_meta,
            "input_hash": prompt_meta["prompt_sha256"],
            "output_path": output_path,
        }

    def _build_stage1_prompt(
        self,
        *,
        item: dict[str, Any],
        input_path: Path,
        chunk_text: str,
        chunk_index: int,
        chunk_count: int,
    ) -> tuple[str, dict[str, Any]]:
        prompt = f"""你是个人投研知识库的 normalize 第一阶段抽取器。

只基于本 chunk 原文整理，不要补充行业常识，不要改写为比原文更确定的结论。
如果原文含糊、ASR 疑似听错或实体不确定，必须写入 Uncertain，不要猜测实体。
本阶段输出只是给第二阶段合并使用，不是最终用户文档。

Item metadata:
- item_id: {item.get('item_id')}
- title: {item.get('title') or ''}
- creator: {item.get('creator_name') or ''}
- source_type: {item.get('source_type') or ''}
- published_at: {item.get('source_published_at') or ''}
- input_path: {input_path}
- chunk: {chunk_index}/{chunk_count}

输出 Markdown，必须使用以下结构：

# Stage1 Chunk Note

## Chunk Summary
用 4-8 句概括本 chunk 的核心内容。

## Candidate Topic Notes

### Topic:
Types:
Time Horizon:
Canonical Terms:
Surface Terms:
Instruments:
Entities:

Summary:
100-180 字，只写本 chunk 能支持的内容。

Details:
- 每条 detail 必须自包含，尽量保留关键数字、条件、时间和作者措辞强度。
- 不要把外部常识或合理推断写成原文事实。
- Canonical Terms / Surface Terms 只写高置信度、用户可能检索的词。
- 对明显 ASR 错词，能高置信度纠正就只写纠正后的词；不能高置信度纠正就不要写入 Terms，可放到 Uncertain。

Potential Tables:
仅当原文有同类、同单位、适合研报式对比的 3 行以上结构化数据时写 Markdown 表格；否则写 None.

Uncertain:
- ASR/实体/数字不确定处。

## Source Chunk
{chunk_text}
"""
        meta = {
            "prompt_source": "normalize_v3_stage1",
            "stage": STAGE1_TEXT,
            "prompt_chars": len(prompt),
            "prompt_sha256": _sha256_text(prompt),
            "input_path": str(input_path),
            "chunk_index": chunk_index,
            "chunk_count": chunk_count,
            "chunk_chars": len(chunk_text),
        }
        return prompt, meta

    def _build_stage2_prompt(
        self,
        *,
        item: dict[str, Any],
        stage1_notes: list[dict[str, Any]],
        visual_state: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        chunk_notes_text = "\n\n".join(
            f"<!-- chunk {row.get('chunk_index')} -->\n{str(row.get('content') or '').strip()}"
            for row in stage1_notes
        )
        visual_notes_text = str(visual_state.get("content") or "").strip()
        visual_section = (
            "无视频视觉补充。"
            if not visual_notes_text
            else "以下是视频截图视觉识别得到的补充证据。它可能包含表格、图表、幻灯片或屏幕文字。只在它能增强或校正文本文档时使用；不要输出 frame id、图片路径或 token/cost。\n\n"
            + visual_notes_text
        )
        prompt = f"""你是个人投研知识库的 normalize 第二阶段合并器。

任务：把第一阶段 chunk notes 和可选视觉识别证据合并成最终用户可读、可索引的 Normalize V3 Markdown。

硬性约束：
- 只使用输入中的信息，不要补充行业常识，不要把合理推断写成原文观点。
- 如果信息来自视觉识别，必须先和文本主线相容；不相容或不确定时写入 quality_flags，不要强行合并。
- topic card 的 Summary 是索引、embedding、rerank、ask answer 的主内容，控制在 100-220 个中文字符左右，必须信息密度高。
- Details 是用户点开 evidence 后阅读的细节，可以比 Summary 详细，但必须可追溯到输入。
- Tables 只放正规研报里也能成立的表格：同类项目、同单位或同一维度对比、通常 3 行以上。不要把零散事实硬塞进表格。
- Types 字段只能从允许枚举中选择，不能新增自创标签；策略更新/调仓/组合计划应归入 overview、viewpoint、prediction、watch 或 risk。
- Canonical Terms 必须是稳定、简洁的规范词，可以是中文、英文、缩写或原文常用表达。
- 不要把两种语言合并成“中文（English）”或“English（中文）”这类括号项；如果两种表达都有检索价值，分别写成两个独立 term。
- Canonical Terms / Surface Terms 只写高置信度、用户可能检索的词；不要写 ASR 错词、疑似实体、纠错说明或低置信度猜测。
- 对明显 ASR 错词，能高置信度纠正就直接使用纠正后的词；不能高置信度纠正就不要放入 Terms，可写入 Quality Flags 或正文说明。
- 不要输出 Visual Source Notes、frame id、图片路径、token、cost 或调试信息。

必须严格输出以下 Markdown 模板，本地 parser 只接受这些标题和字段：

# Normalized Note

Schema Version: 3
Canonical Title:
Source Shape:
Coverage Density:
Time Sensitivity:

## Doc Description

一段话说明这份内容是什么、覆盖哪些主线。

## Doc Summary

比单个 card 更高层的整体摘要，覆盖主要结论、计划、风险和观察项。

## Primary Topics
- ...

## Secondary Topics
- ...

## Canonical Terms
- ...

## Surface Terms
- ...

## Topic Cards

### Topic:
Types:
Time Horizon:
Canonical Terms:
Surface Terms:
Instruments:
Entities:
Evidence Refs:
Quality Flags:

Summary:
100-220 字摘要。

Details:
- 自包含细节。

Tables:
None.

如需表格，Tables 写法：
#### 表格标题
| 列1 | 列2 |
| --- | --- |
| ... | ... |

允许枚举：
- Source Shape: deep_dive, roundup, meeting, lecture, news_reaction, mixed, unknown
- Coverage Density: deep, broad, balanced, shallow, unknown
- Time Sensitivity: high, medium, low, unknown
- Types: overview, viewpoint, prediction, risk, watch, method, knowledge, fact
Types 只能使用上述 8 个值。不确定时留空或使用 overview。

Item metadata:
- item_id: {item.get('item_id')}
- title: {item.get('title') or ''}
- creator: {item.get('creator_name') or ''}
- source_type: {item.get('source_type') or ''}
- published_at: {item.get('source_published_at') or ''}
- source_url: {item.get('source_url') or ''}

## Stage1 Text Notes
{chunk_notes_text}

## Visual Evidence Notes
{visual_section}
"""
        meta = {
            "prompt_source": "normalize_v3_stage2_merge",
            "stage": STAGE2_MERGE,
            "prompt_chars": len(prompt),
            "prompt_sha256": _sha256_text(prompt),
            "stage1_chunks": len(stage1_notes),
            "visual_status": visual_state.get("status"),
            "visual_notes_path": visual_state.get("path"),
            "visual_chars": len(visual_notes_text),
        }
        return prompt, meta

    def _stage1_state(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        manifest_path = self._stage1_manifest_path(item_id)
        if not manifest_path.exists():
            return {"ready": False, "status": "missing"}
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"ready": False, "status": "invalid_manifest"}
        chunk_count = int(manifest.get("chunk_count") or 0)
        if chunk_count < 1:
            return {"ready": False, "status": "invalid_chunk_count"}
        missing = [index for index in range(1, chunk_count + 1) if not self._stage1_chunk_path(item_id, index).exists()]
        return {
            "ready": not missing,
            "status": "ready" if not missing else "missing_chunks",
            "chunk_count": chunk_count,
            "missing_chunks": missing,
            "manifest": manifest,
        }

    def _visual_state(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        paths = item_paths(self.paths, item_id)
        visual_path = paths.extracted_dir / "visual" / "vision_notes.md"
        if str(item.get("source_type") or "") not in {"bilibili_video", "xiaohongshu_live_replay", "tencent_meeting_recording"}:
            return {"ready": True, "status": "skipped_no_video", "content": "", "path": None}
        if visual_path.exists():
            return {"ready": True, "status": "succeeded", "content": visual_path.read_text(encoding="utf-8"), "path": str(visual_path)}
        try:
            return self._ensure_visual_state(item)
        except Exception as exc:  # noqa: BLE001
            self._upsert_stage_run(
                item_id=item_id,
                stage="visual",
                status="failed",
                model=f"{self.settings.visual_frame_selection_model},{self.settings.visual_vision_model}",
                input_hash=str(item.get("updated_at") or item_id),
                output_path=visual_path,
                usage_json={},
                metadata_json={},
                error_text=str(exc),
            )
            raise

    def _visual_batch_state(self, item: dict[str, Any]) -> dict[str, Any]:
        state = self.visual.batch_state(item)
        if state.get("ready"):
            path_text = state.get("path")
            path = Path(str(path_text)) if path_text else None
            content = path.read_text(encoding="utf-8") if path and path.exists() else ""
            return {
                "ready": True,
                "status": state.get("status"),
                "content": content,
                "path": str(path) if path else None,
                "usage": state.get("usage") or {},
                "cost": state.get("cost") or {},
            }
        if state.get("error"):
            raise RuntimeError(str(state["error"]))
        return state

    def _ensure_visual_state(self, item: dict[str, Any]) -> dict[str, Any]:
        result = self.visual.ensure_visual_notes(item)
        status = str(result.get("status") or "")
        path_text = result.get("vision_notes_path")
        path = Path(str(path_text)) if path_text else None
        if status in {"skipped_no_video", "skipped_disabled", "disabled"}:
            return {"ready": True, "status": status, "content": "", "path": str(path) if path else None, "usage": result.get("usage") or {}}
        if status in {"succeeded", "cached"} and path and path.exists():
            return {
                "ready": True,
                "status": status,
                "content": path.read_text(encoding="utf-8"),
                "path": str(path),
                "usage": result.get("usage") or {},
                "cost": result.get("cost") or {},
            }
        raise RuntimeError(f"visual extraction did not produce usable notes: {status}")

    def _public_visual_state(self, visual_state: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": visual_state.get("status"),
            "path": visual_state.get("path"),
            "usage": visual_state.get("usage") or {},
            "cost": visual_state.get("cost") or {},
        }

    def _split_text(self, text: str) -> list[str]:
        max_chars = max(4000, int(self.settings.normalize_chunk_chars))
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("normalize input is empty")
        if len(cleaned) <= max_chars:
            return [cleaned]
        chunks: list[str] = []
        paragraphs = cleaned.splitlines()
        current: list[str] = []
        current_len = 0
        for paragraph in paragraphs:
            piece = paragraph.rstrip()
            piece_len = len(piece) + 1
            if current and current_len + piece_len > max_chars:
                chunks.append("\n".join(current).strip())
                current = []
                current_len = 0
            if piece_len > max_chars:
                if current:
                    chunks.append("\n".join(current).strip())
                    current = []
                    current_len = 0
                for start in range(0, len(piece), max_chars):
                    chunks.append(piece[start : start + max_chars].strip())
                continue
            current.append(piece)
            current_len += piece_len
        if current:
            chunks.append("\n".join(current).strip())
        return [chunk for chunk in chunks if chunk]

    def _stage1_dir(self, item_id: str) -> Path:
        return item_paths(self.paths, item_id).normalized_dir / "stage1_text"

    def _stage1_manifest_path(self, item_id: str) -> Path:
        return self._stage1_dir(item_id) / "manifest.json"

    def _stage1_chunk_path(self, item_id: str, index: int) -> Path:
        return self._stage1_dir(item_id) / f"chunk_{index:04d}.md"

    def _write_stage1_manifest(self, *, item_id: str, input_path: Path, input_hash: str, chunk_count: int) -> None:
        write_json(
            self._stage1_manifest_path(item_id),
            {
                "schema_version": 3,
                "stage": STAGE1_TEXT,
                "item_id": item_id,
                "input_path": str(input_path),
                "input_hash": input_hash,
                "chunk_count": chunk_count,
                "updated_at": utc_now_iso(),
            },
        )

    def _write_ready_stage1_manifests(self, batch_manifest: dict[str, Any]) -> None:
        by_item: dict[str, list[dict[str, Any]]] = {}
        for row in batch_manifest.get("items", []):
            by_item.setdefault(str(row["item_id"]), []).append(row)
        for item_id, rows in by_item.items():
            manifest_path = self._stage1_manifest_path(item_id)
            if not manifest_path.exists():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            chunk_count = int(manifest.get("chunk_count") or len(rows))
            if all(self._stage1_chunk_path(item_id, index).exists() for index in range(1, chunk_count + 1)):
                manifest["status"] = "ready"
                manifest["updated_at"] = utc_now_iso()
                write_json(manifest_path, manifest)

    def _read_stage1_notes(self, item_id: str) -> list[dict[str, Any]]:
        state = self._stage1_state({"item_id": item_id})
        if not state["ready"]:
            raise RuntimeError(f"stage1 text notes are not ready for {item_id}: {state.get('status')}")
        notes: list[dict[str, Any]] = []
        for index in range(1, int(state["chunk_count"]) + 1):
            path = self._stage1_chunk_path(item_id, index)
            notes.append({"chunk_index": index, "path": path, "content": path.read_text(encoding="utf-8")})
        return notes

    def _iter_batch_output_payloads(self, file_id: str) -> list[dict[str, Any]]:
        text = self._download_file_text(file_id)
        rows: list[dict[str, Any]] = []
        for line in text.splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def _upsert_stage_run(
        self,
        *,
        item_id: str,
        stage: str,
        status: str,
        model: str,
        input_hash: str,
        output_path: Path | None,
        usage_json: dict[str, Any],
        metadata_json: dict[str, Any],
        batch_id: str | None = None,
        error_text: str | None = None,
    ) -> None:
        now = utc_now_iso()
        self.db.upsert_normalize_stage_run(
            {
                "stage_run_id": stable_id("nrun", f"{item_id}:{stage}:{input_hash}", length=24),
                "item_id": item_id,
                "stage": stage,
                "status": status,
                "model": model,
                "batch_id": batch_id,
                "input_hash": input_hash,
                "output_path": str(output_path) if output_path else None,
                "usage_json": usage_json,
                "metadata_json": metadata_json,
                "error_text": error_text,
                "created_at": now,
                "updated_at": now,
            }
        )

    @staticmethod
    def _message_content(response_payload: dict[str, Any]) -> str:
        content = response_payload["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("model response content is not a string")
        return content

    def _chat_completion(self, prompt_text: str, *, model: str) -> dict[str, Any]:
        response = httpx.post(
            f"{self._api_base_url()}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt_text}],
                "temperature": self.settings.llm_temperature,
                "enable_thinking": False,
            },
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        logger.info(
            "normalize completion model=%s id=%s usage=%s",
            model,
            payload.get("id"),
            json.dumps(payload.get("usage", {}), ensure_ascii=False, sort_keys=True),
        )
        return payload

    def _normalize_input_path(self, item_id: str) -> Path:
        paths = item_paths(self.paths, item_id)
        candidates = [
            paths.extracted_dir / "source_text.md",
            paths.extracted_dir / "transcript.md",
            paths.extracted_dir / "source_text.txt",
            paths.extracted_dir / "transcript.txt",
            paths.extracted_dir / "transcript_sparse.md",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        raise FileNotFoundError(f"missing normalize input files under {paths.extracted_dir}")

    def _upload_batch_file(self, request_file: Path) -> str:
        with request_file.open("rb") as handle:
            response = httpx.post(
                f"{self._api_base_url()}/files",
                headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                data={"purpose": "batch"},
                files={"file": (request_file.name, handle, "application/jsonl")},
                timeout=self.settings.llm_timeout_seconds,
            )
        response.raise_for_status()
        payload = response.json()
        logger.info("normalize batch upload response=%s", json.dumps(payload, ensure_ascii=False))
        return str(payload["id"])

    def _create_batch(self, input_file_id: str) -> dict[str, Any]:
        response = httpx.post(
            f"{self._api_base_url()}/batches",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "input_file_id": input_file_id,
                "endpoint": "/v1/chat/completions",
                "completion_window": self.settings.llm_batch_completion_window,
            },
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        logger.info("normalize batch create response=%s", json.dumps(payload, ensure_ascii=False))
        return payload

    def _get_batch(self, batch_id: str) -> dict[str, Any]:
        response = httpx.get(
            f"{self._api_base_url()}/batches/{batch_id}",
            headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def _download_file_text(self, file_id: str) -> str:
        response = httpx.get(
            f"{self._api_base_url()}/files/{file_id}/content",
            headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        return response.text

    def _api_base_url(self) -> str:
        base_url = self.settings.llm_base_url.rstrip("/")
        if not base_url:
            raise RuntimeError("KB_LLM_BASE_URL is not configured")
        base_url = base_url.replace("://batch.dashscope.aliyuncs.com/", "://dashscope.aliyuncs.com/")
        if base_url.endswith("/chat/completions"):
            return base_url[: -len("/chat/completions")]
        if base_url.endswith("/v1"):
            return base_url
        return f"{base_url}/v1"

    def _batch_root(self) -> Path:
        root = self.paths.tool_cache_dir / BATCH_TOOL_DIR / "pending"
        root.mkdir(parents=True, exist_ok=True)
        (root.parent / "completed").mkdir(parents=True, exist_ok=True)
        return root

    def _completed_manifest_path(self, name: str) -> Path:
        completed_dir = self.paths.tool_cache_dir / BATCH_TOOL_DIR / "completed"
        completed_dir.mkdir(parents=True, exist_ok=True)
        return completed_dir / name

    def _validate_config(self) -> None:
        if not self.settings.llm_base_url:
            raise RuntimeError("KB_LLM_BASE_URL is required for kb normalize")
        if not self.settings.llm_api_key:
            raise RuntimeError("KB_LLM_API_KEY is required for kb normalize")
        parsed = urlparse(self.settings.llm_base_url)
        host = parsed.netloc.lower()
        path = parsed.path
        if host.endswith(".maas.aliyuncs.com") and "compatible-mode" not in path:
            raise RuntimeError(
                "KB_LLM_BASE_URL must use the DashScope OpenAI-compatible base URL, "
                "for example: https://dashscope.aliyuncs.com/compatible-mode/v1. "
                "Do not use apiHost or an internal *.maas.aliyuncs.com endpoint."
            )

    def _log_batch_payload(self, phase: str, batch_id: str, batch_payload: dict[str, Any]) -> None:
        logger.info(
            "normalize batch %s batch_id=%s payload=%s",
            phase,
            batch_id,
            json.dumps(batch_payload, ensure_ascii=False, sort_keys=True),
        )
