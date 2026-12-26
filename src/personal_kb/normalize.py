from __future__ import annotations

import json
import logging
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from .config import AppPaths, Settings
from .db import Database
from .llm_payloads import build_chat_completion_payload
from .note_adapter import canonicalize_model_note, is_v3_structured_note
from .normalization import (
    OpenAICompatibleLLMClient,
    PROMPT_PLACEHOLDER as PROMPT_PLACEHOLDER,
    STAGE1_TEXT,
    STAGE2_MERGE,
    build_stage1_prompt,
    build_stage2_prompt,
    normalize_input_path,
    sanitize_source_text_for_prompt,
    sha256_text,
    split_text,
)
from .normalization.artifacts import (
    read_stage1_notes,
    stage1_chunk_path,
    stage1_dir,
    stage1_manifest_path,
    stage1_state,
    write_ready_stage1_manifests,
    write_stage1_manifest,
)
from .normalization.batch_store import InvalidBatchManifest, NormalizeBatchStore
from .normalization.backends import ModelStageError, StageRunner, build_stage_runner, model_stage, stage_result_to_raw_payload
from .normalization.insights import insights_prompt
from .storage import item_paths, sha256_file, stable_id, write_json
from .utils import utc_now_iso
from .visual_extraction import VIDEO_SOURCE_TYPES, VideoVisualExtractionService, VISUAL_RECOGNIZE_STAGE, VISUAL_SELECT_STAGE

logger = logging.getLogger(__name__)

_sanitize_source_text_for_prompt = sanitize_source_text_for_prompt
_sha256_text = sha256_text
_VISUAL_BATCH_STATE_LOCK = threading.Lock()
_MAX_LOCKED_BATCH_ITEMS = 256

# A complete source for direct writing, or verified research notes for a merge.
WritingInput = str | list[dict[str, Any]]


class NormalizationService:
    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.visual = VideoVisualExtractionService(root=root, paths=paths, settings=settings, db=db)
        self.llm_client = OpenAICompatibleLLMClient(settings=settings)
        self.batch_store = NormalizeBatchStore(paths)
        self.stage_runner: StageRunner = build_stage_runner(
            root=root,
            paths=paths,
            settings=settings,
            chat_completion=lambda prompt_text, model: self._chat_completion(prompt_text, model=model),
            message_content=self._message_content,
        )

    def normalize_items(self, items: list[dict[str, Any]], *, use_batch: bool = False) -> list[dict[str, Any]]:
        self._validate_config()
        observed_pending: set[str] = set()
        results = self._collect_batch_updates(observed_pending=observed_pending)
        # A synchronous call owns only its current item. Bound the number of
        # open file locks for bulk submissions and large libraries.
        group_size = _MAX_LOCKED_BATCH_ITEMS if use_batch else 1
        unique_items = list({item["item_id"]: item for item in items}.values())
        for start in range(0, len(unique_items), group_size):
            with ExitStack() as locks:
                locked_items = []
                for item in unique_items[start : start + group_size]:
                    item_id = str(item["item_id"])
                    if locks.enter_context(self.batch_store.item_lock(item_id)):
                        locked_items.append(item)
                    else:
                        results.append({"item_id": item_id, "status": "blocked", "reason": "normalize_in_progress"})
                if locked_items:
                    self._normalize_locked_items(
                        locked_items, results=results, use_batch=use_batch, observed_pending=observed_pending
                    )
        return results

    def _normalize_locked_items(
        self,
        items: list[dict[str, Any]],
        *,
        results: list[dict[str, Any]],
        use_batch: bool,
        observed_pending: set[str],
    ) -> list[dict[str, Any]]:
        updated_final_item_ids = {
            str(row["item_id"])
            for row in results
            if row.get("item_id") and row.get("status") in {"normalized", "recovered"}
        }
        pending = self._pending_item_stages()
        collection_retry_item_ids = {row["item_id"] for row in results if row.get("retryable") and row.get("item_id")}

        if use_batch and self.settings.normalize_backend == "codex_subagent":
            return self._normalize_items_codex_queue(
                items,
                results=results,
                updated_final_item_ids=updated_final_item_ids,
                pending=pending,
            )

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
                    item_pending = pending.get(item_id, {})
                    if item_pending:
                        if item_id in collection_retry_item_ids:
                            continue
                        # A different process may have submitted this batch since
                        # collection. Only take over a batch we verified this run.
                        if any(row["manifest_path"] not in observed_pending for row in item_pending.values()):
                            results.extend(self._pending_batch_rows(item_id, item_pending))
                            continue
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
                    self._mark_item_failed(item_id, exc)
                    results.append({"item_id": item_id, "status": "failed", "error": str(exc)})
                continue

            try:
                item_pending = pending.get(item_id, {})
                if item_pending:
                    results.extend(self._pending_batch_rows(item_id, item_pending))
                    if STAGE2_MERGE in item_pending:
                        continue
                requests = []
                if STAGE1_TEXT in item_pending:
                    text_state = {"ready": False, "status": "pending_batch"}
                else:
                    requests, direct = self._prepare_text(item, use_batch=True)
                    text_state = {"ready": True, "direct": direct} if direct is not None else self._stage1_state(item)
                stage1_requests.extend(requests)
                pending_visual_stage = next(
                    (
                        stage
                        for stage in (VISUAL_SELECT_STAGE, VISUAL_RECOGNIZE_STAGE)
                        if stage in item_pending
                    ),
                    None,
                )
                visual_state = (
                    {"ready": False, "status": "pending_batch", "stage": pending_visual_stage}
                    if pending_visual_stage
                    else self._visual_batch_state(item)
                )
                # Pending work has already been reported above. Treat it as
                # queued for output purposes so we do not emit a redundant
                # "blocked: pending_batch" row for the same stage.
                queued_for_item = bool(item_pending or requests)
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
                if text_state["ready"] and visual_state["ready"] and not item_pending:
                    stage2 = self._build_stage2_batch_request(
                        item, text_state=text_state, visual_state=self._visual_state(item)
                    )
                    stage2_requests.append(stage2)
                    queued_for_item = True
                if not queued_for_item and (not text_state["ready"] or not visual_state["ready"]):
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "blocked",
                            "stage": visual_state.get("stage") or STAGE1_TEXT,
                            "reason": visual_state.get("status") if not visual_state["ready"] else text_state.get("status"),
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                logger.exception("normalize batch preparation failed item_id=%s", item_id)
                self._mark_item_failed(item_id, exc)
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
            self._validate_openai_compatible_config(context="submit visual frame selection batch")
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
            self._validate_openai_compatible_config(context="submit visual recognition batch")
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

    def _normalize_items_codex_queue(
        self,
        items: list[dict[str, Any]],
        *,
        results: list[dict[str, Any]],
        updated_final_item_ids: set[str],
        pending: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        visual_select_requests: list[dict[str, Any]] = []
        visual_recognize_requests: list[dict[str, Any]] = []
        runnable_items: list[dict[str, Any]] = []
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
            if item_id in pending:
                results.extend(self._pending_batch_rows(item_id, pending[item_id]))
                continue
            runnable_items.append(item)

        for row in self._run_codex_queue_items(runnable_items):
            if row.get("status") == "_visual_requests":
                requests = list(row.get("requests") or [])
                if row.get("stage") == VISUAL_SELECT_STAGE:
                    visual_select_requests.extend(requests)
                elif row.get("stage") == VISUAL_RECOGNIZE_STAGE:
                    visual_recognize_requests.extend(requests)
                continue
            results.append(row)

        if visual_select_requests:
            batch_id, _manifest = self._submit_batch_requests(
                requests=visual_select_requests,
                stage=VISUAL_SELECT_STAGE,
                model=self.settings.visual_frame_selection_model,
            )
            for item_id in sorted({str(request["item_id"]) for request in visual_select_requests}):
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
            for item_id in sorted({str(request["item_id"]) for request in visual_recognize_requests}):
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

    def _run_codex_queue_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return []
        workers = min(max(1, self.settings.codex_workers), len(items))
        if workers == 1:
            rows: list[dict[str, Any]] = []
            for item in items:
                rows.extend(self._run_codex_queue_item(item))
            return rows

        rows: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="codex-normalize") as executor:
            futures = {executor.submit(self._run_codex_queue_item_in_worker, item): item for item in items}
            for future in as_completed(futures):
                item = futures[future]
                item_id = str(item["item_id"])
                try:
                    rows.extend(future.result())
                except Exception as exc:  # noqa: BLE001
                    logger.exception("codex normalize worker failed item_id=%s", item_id)
                    self._mark_item_failed(item_id, exc)
                    rows.append({"item_id": item_id, "status": "failed", "error": str(exc), "queue": "codex_subagent"})
        return rows

    def _run_codex_queue_item_in_worker(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        db = Database(self.paths.meta_db)
        try:
            service = NormalizationService(root=self.root, paths=self.paths, settings=self.settings, db=db)
            service.stage_runner = self.stage_runner
            return service._run_codex_queue_item(item)
        finally:
            db.close()

    def _run_codex_queue_item(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        item_id = str(item["item_id"])
        try:
            text = self._prepare_text_sync(item)
            with _VISUAL_BATCH_STATE_LOCK:
                visual_state = self._visual_batch_state(item)
            if not visual_state["ready"]:
                requests = list(visual_state.get("requests") or [])
                if requests:
                    self._validate_openai_compatible_config(context="submit Codex visual batch")
                    return [
                        {
                            "item_id": item_id,
                            "status": "_visual_requests",
                            "stage": visual_state.get("stage") or "visual",
                            "requests": requests,
                        }
                    ]
                return [
                    {
                        "item_id": item_id,
                        "status": "blocked",
                        "stage": visual_state.get("stage") or "visual",
                        "reason": visual_state.get("status"),
                        "queue": "codex_subagent",
                    }
                ]
            note = self._run_stage2_sync(
                item,
                text=text,
                visual_state=visual_state,
            )
            return [
                {
                    "item_id": item_id,
                    "status": "normalized",
                    "provider": note["provider"],
                    "model": note["model_name"],
                    "schema_version": 3,
                    "queue": "codex_subagent",
                    "workers": self.settings.codex_workers,
                }
            ]
        except Exception as exc:  # noqa: BLE001
            logger.exception("codex normalize queue failed item_id=%s", item_id)
            self._mark_item_failed(item_id, exc)
            return [{"item_id": item_id, "status": "failed", "error": str(exc), "queue": "codex_subagent"}]

    def collect_batch_updates(self) -> list[dict[str, Any]]:
        self._validate_config()
        return self._collect_batch_updates()

    def _normalize_item_sync(self, item: dict[str, Any]) -> dict[str, Any]:
        text = self._prepare_text_sync(item)
        visual_state = self._ensure_visual_state(item)
        return self._run_stage2_sync(item, text=text, visual_state=visual_state)

    def _prepare_text_sync(self, item: dict[str, Any]) -> WritingInput:
        item_id = str(item["item_id"])
        requests, direct = self._prepare_text(item, use_batch=False)
        if direct is not None:
            return direct
        for request in requests:
            prompt_meta = request["prompt_meta"]
            logger.info(
                "normalize stage1 sync item_id=%s chunk=%s/%s chars=%s sha256=%s",
                item_id,
                request["chunk_index"],
                request["chunk_count"],
                prompt_meta["prompt_chars"],
                prompt_meta["prompt_sha256"],
            )
            with model_stage(self.stage_runner.provider, self.stage_runner.model_name):
                stage_result = self.stage_runner.run_stage1(
                    item_id=item_id,
                    prompt_text=request["prompt_text"],
                    prompt_meta=prompt_meta,
                    output_path=request["output_path"],
                )
            self._record_stage1_chunk(
                request,
                content=stage_result.content,
                model=stage_result.model_name,
                usage_json=stage_result.usage_json,
                metadata_json=stage_result.metadata_json,
            )

        if requests:
            self._write_ready_stage1_manifests({"items": requests})
        return self._read_stage1_notes(item_id)

    def _run_stage2_sync(
        self,
        item: dict[str, Any],
        *,
        text: WritingInput,
        visual_state: dict[str, Any],
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        prompt_text, prompt_meta = self._build_stage2_prompt(
            item=item,
            text=text,
            visual_state=visual_state,
        )
        logger.info(
            "normalize stage2 sync item_id=%s source=%s chars=%s sha256=%s",
            item_id,
            prompt_meta["prompt_source"],
            prompt_meta["prompt_chars"],
            prompt_meta["prompt_sha256"],
        )
        output_path = item_paths(self.paths, item_id).normalized_dir / "model_note.md"
        with model_stage(self.stage_runner.provider, self.stage_runner.model_name):
            stage_result = self.stage_runner.run_stage2(
                item_id=item_id,
                prompt_text=prompt_text,
                prompt_meta=prompt_meta,
                output_path=output_path,
            )
        generated_at = utc_now_iso()
        try:
            content = stage_result.content
            canonical = canonicalize_model_note(
                content, item=item, generated_at=generated_at, mode=prompt_meta.get("normalize_mode", "research")
            )
            if not is_v3_structured_note(canonical):
                raise ValueError("normalize stage2 did not produce schema_version 3")
        except Exception as exc:  # noqa: BLE001
            self._write_failed_raw_output(
                item_id=item_id,
                raw_payload=stage_result_to_raw_payload(
                    result=stage_result,
                    generated_at=generated_at,
                    request_metadata=prompt_meta,
                    error=str(exc),
                ),
            )
            self._upsert_stage_run(
                item_id=item_id,
                stage=STAGE2_MERGE,
                status="failed",
                model=stage_result.model_name,
                input_hash=prompt_meta["prompt_sha256"],
                output_path=None,
                usage_json=stage_result.usage_json,
                metadata_json=stage_result.metadata_json,
                error_text=str(exc),
            )
            raise ModelStageError(str(exc), provider=stage_result.provider, model=stage_result.model_name) from exc
        note = self._persist_normalized_note(
            item_id=item_id,
            canonical=canonical,
            raw_payload=stage_result_to_raw_payload(
                result=stage_result,
                generated_at=generated_at,
                request_metadata=prompt_meta,
                visual_state=self._public_visual_state(visual_state),
            ),
            provider=stage_result.provider,
            model_name=stage_result.model_name,
            generated_at=generated_at,
            model_note_text=content,
        )
        self._upsert_stage_run(
            item_id=item_id,
            stage=STAGE2_MERGE,
            status="succeeded",
            model=stage_result.model_name,
            input_hash=prompt_meta["prompt_sha256"],
            output_path=output_path,
            usage_json=stage_result.usage_json,
            metadata_json=stage_result.metadata_json,
        )
        return note

    def delete_notes(self, item_ids: list[str]) -> dict[str, Any]:
        removed = 0
        ordered = sorted(set(item_ids))
        for start in range(0, len(ordered), _MAX_LOCKED_BATCH_ITEMS):
            group = ordered[start : start + _MAX_LOCKED_BATCH_ITEMS]
            with ExitStack() as locks:
                for item_id in group:
                    locks.enter_context(self.batch_store.item_lock(item_id, blocking=True))
                removed += self._delete_locked_notes(group)["count"]
        return {"status": "deleted", "item_ids": item_ids, "count": removed}

    def _delete_locked_notes(self, item_ids: list[str]) -> dict[str, Any]:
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
        submitted_at = utc_now_iso()
        batch_request_id = f"batchreq_{uuid4().hex}"
        request_file = batch_root / f"{batch_request_id}.jsonl"
        manifest_file = batch_root / f"{batch_request_id}.json"

        try:
            with request_file.open("w", encoding="utf-8") as handle:
                for request in requests:
                    custom_id = str(request["custom_id"])
                    body = request.get("body")
                    if not isinstance(body, dict):
                        prompt_text = str(request["prompt_text"])
                        body = build_chat_completion_payload(
                            model=model,
                            messages=[{"role": "user", "content": prompt_text}],
                            temperature=self.settings.llm_temperature,
                        )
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

        try:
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
            self.batch_store.write_manifest(manifest_file, manifest)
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
        except Exception:
            if not manifest_file.exists():
                request_file.unlink(missing_ok=True)
            raise

    def _collect_batch_updates(self, *, observed_pending: set[str] | None = None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for manifest_path in self.batch_store.pending_manifest_paths():
            try:
                manifest = self.batch_store.read_manifest(manifest_path)
                if manifest is None:
                    continue
                # The item set can only shrink. Re-read after claiming it so collection
                # cannot restore a detached item or process a batch another caller moved.
                item_ids = sorted({str(row["item_id"]) for row in manifest.get("items", [])})
                with ExitStack() as locks:
                    if not all(locks.enter_context(self.batch_store.item_lock(item_id)) for item_id in item_ids):
                        continue
                    manifest = self.batch_store.read_manifest(manifest_path)
                    if manifest is None:
                        continue
                    results.extend(self._collect_locked_batch(manifest_path, manifest, observed_pending=observed_pending))
            except InvalidBatchManifest as exc:
                error = f"unable to read normalize batch manifest {manifest_path}: {exc}"
                logger.warning("%s", error)
                results.append(
                    {
                        "status": "failed",
                        "reason": "invalid_batch_manifest",
                        "manifest_path": str(manifest_path),
                        "retryable": True,
                        "error": error,
                    }
                )
        return results

    def _collect_locked_batch(
        self,
        manifest_path: Path,
        manifest: dict[str, Any],
        *,
        observed_pending: set[str] | None,
    ) -> list[dict[str, Any]]:
        batch_id = str(manifest["batch_id"])
        operation = "check batch status"
        try:
            if self.settings.normalize_backend == "codex_subagent":
                self._validate_openai_compatible_config(context="collect pending visual/openai-compatible batch results")
            batch_payload = self._get_batch(batch_id)
            self._log_batch_payload("collect", batch_id, batch_payload)
            status = str(batch_payload.get("status") or "")
            output_payloads: list[dict[str, Any]] = []
            error_payloads: list[dict[str, Any]] = []
            if status == "completed":
                # Read both remote files before modifying local state, so that a
                # failed download leaves the whole batch available for retry.
                for field, payloads in (("output_file_id", output_payloads), ("error_file_id", error_payloads)):
                    if file_id := batch_payload.get(field):
                        operation = f"download {field}"
                        payloads.extend(self._iter_batch_output_payloads(str(file_id)))
            operation = "apply batch results"
            if status in {"validating", "queued", "running", "in_progress", "finalizing", "cancelling"}:
                self.batch_store.write_manifest(manifest_path, {**manifest, "status": status})
                if observed_pending is not None:
                    observed_pending.add(str(manifest_path))
            elif status == "completed":
                return self._process_completed_batch(manifest_path, manifest, output_payloads, error_payloads)
            elif status in {"failed", "cancelled", "expired"}:
                return self._process_failed_batch(manifest_path, manifest, batch_payload)
            return []
        except Exception as exc:  # noqa: BLE001
            error = f"unable to {operation} for normalize batch {batch_id}: {exc}"
            logger.warning("%s", error)
            return [
                {
                    "item_id": item_id,
                    "status": "failed",
                    "stage": str(manifest.get("stage") or STAGE2_MERGE),
                    "batch_id": batch_id,
                    "reason": "batch_collection_error",
                    "retryable": True,
                    "error": error,
                }
                for item_id in sorted({str(row["item_id"]) for row in manifest.get("items", [])})
            ]

    def _process_completed_batch(
        self,
        manifest_path: Path,
        manifest: dict[str, Any],
        output_payloads: list[dict[str, Any]],
        error_payloads: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        stage = str(manifest.get("stage") or STAGE2_MERGE)
        if stage == STAGE1_TEXT:
            results = self._process_completed_stage1_batch(manifest, output_payloads, error_payloads)
        elif stage == VISUAL_SELECT_STAGE:
            results = self._process_completed_visual_select_batch(manifest, output_payloads, error_payloads)
        elif stage == VISUAL_RECOGNIZE_STAGE:
            results = self._process_completed_visual_recognize_batch(manifest, output_payloads, error_payloads)
        elif stage == STAGE2_MERGE:
            results = self._process_completed_stage2_batch(manifest, output_payloads, error_payloads)
        else:
            results = self._process_failed_manifest_items(manifest, f"unknown normalize batch stage: {stage}")
        self.batch_store.move_to_completed(manifest_path)
        return results

    def _process_completed_stage1_batch(
        self,
        manifest: dict[str, Any],
        output_payloads: list[dict[str, Any]],
        error_payloads: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        for payload in output_payloads:
            custom_id = str(payload.get("custom_id") or "")
            request = request_by_id.get(custom_id)
            if not request:
                continue
            processed.add(custom_id)
            item_id = str(request["item_id"])
            try:
                content = self._message_content(payload["response"]["body"])
                self._record_stage1_chunk(
                    request,
                    content=content,
                    model=str(manifest.get("model") or self.settings.llm_model),
                    batch_id=str(manifest["batch_id"]),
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
        for payload in error_payloads:
            custom_id = str(payload.get("custom_id") or "")
            request = request_by_id.get(custom_id)
            if not request or custom_id in processed:
                continue
            processed.add(custom_id)
            error_text = json.dumps(payload.get("error"), ensure_ascii=False)
            item_id = str(request["item_id"])
            self._mark_stage_failed(item_id, STAGE1_TEXT, error_text, request=request, manifest=manifest, payload=payload)
            results.append({"item_id": item_id, "status": "failed", "stage": STAGE1_TEXT, "error": error_text, "batch_id": manifest["batch_id"]})
        results.extend(self._mark_missing_batch_outputs(manifest=manifest, stage=STAGE1_TEXT, request_by_id=request_by_id, processed=processed))
        self._write_ready_stage1_manifests(manifest)
        return results

    def _process_completed_visual_select_batch(
        self,
        manifest: dict[str, Any],
        output_payloads: list[dict[str, Any]],
        error_payloads: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        touched_items: set[str] = set()
        for payload in output_payloads:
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
        for payload in error_payloads:
            custom_id = str(payload.get("custom_id") or "")
            request = request_by_id.get(custom_id)
            if not request or custom_id in processed:
                continue
            processed.add(custom_id)
            item_id = str(request["item_id"])
            error_text = json.dumps(payload.get("error"), ensure_ascii=False)
            self._mark_stage_failed(item_id, VISUAL_SELECT_STAGE, error_text, request=request, manifest=manifest, payload=payload)
            results.append({"item_id": item_id, "status": "failed", "stage": VISUAL_SELECT_STAGE, "error": error_text, "batch_id": manifest["batch_id"]})
        results.extend(self._mark_missing_batch_outputs(manifest=manifest, stage=VISUAL_SELECT_STAGE, request_by_id=request_by_id, processed=processed))
        for item_id in touched_items:
            self.visual.finalize_frame_selection_if_ready(item_id)
        return results

    def _process_completed_visual_recognize_batch(
        self,
        manifest: dict[str, Any],
        output_payloads: list[dict[str, Any]],
        error_payloads: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        touched_items: set[str] = set()
        for payload in output_payloads:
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
        for payload in error_payloads:
            custom_id = str(payload.get("custom_id") or "")
            request = request_by_id.get(custom_id)
            if not request or custom_id in processed:
                continue
            processed.add(custom_id)
            item_id = str(request["item_id"])
            touched_items.add(item_id)
            error = payload.get("error") or {}
            error_text = json.dumps(error, ensure_ascii=False)
            self.visual.process_vision_recognition_batch_error(request=request, error=error if isinstance(error, dict) else {"message": error_text})
            self._upsert_stage_run(
                item_id=item_id,
                stage=VISUAL_RECOGNIZE_STAGE,
                status="skipped",
                model=str(manifest.get("model") or self.settings.visual_vision_model),
                batch_id=str(manifest["batch_id"]),
                input_hash=str(request["input_hash"]),
                output_path=Path(str(request["output_path"])),
                usage_json={},
                metadata_json={**(request.get("prompt_meta") or {}), "skip_reason": error},
                error_text=error_text,
            )
            results.append(
                {
                    "item_id": item_id,
                    "status": "stage_skipped",
                    "stage": VISUAL_RECOGNIZE_STAGE,
                    "error": error_text,
                    "batch_id": manifest["batch_id"],
                }
            )
        results.extend(self._mark_missing_batch_outputs(manifest=manifest, stage=VISUAL_RECOGNIZE_STAGE, request_by_id=request_by_id, processed=processed))
        for item_id in touched_items:
            self.visual.finalize_vision_notes_if_ready(item_id)
        return results

    def _process_completed_stage2_batch(
        self,
        manifest: dict[str, Any],
        output_payloads: list[dict[str, Any]],
        error_payloads: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        request_by_id = {str(row["custom_id"]): row for row in manifest.get("items", [])}
        processed: set[str] = set()
        for payload in output_payloads:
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
                # Parse with the submitted format, even when collected by a later process.
                mode = (request.get("prompt_meta") or {}).get("normalize_mode", "research")
                canonical = canonicalize_model_note(content, item=item, generated_at=generated_at, mode=mode)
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
                        "model": self._failed_batch_model(manifest, payload),
                        "generated_at": utc_now_iso(),
                        "stage": STAGE2_MERGE,
                        "batch_id": manifest["batch_id"],
                        "response_payload": payload,
                        "error": str(exc),
                    },
                )
                self._mark_stage_failed(item_id, STAGE2_MERGE, str(exc), request=request, manifest=manifest, payload=payload)
                results.append({"item_id": item_id, "status": "failed", "stage": STAGE2_MERGE, "error": str(exc), "batch_id": manifest["batch_id"]})
        for payload in error_payloads:
            custom_id = str(payload.get("custom_id") or "")
            request = request_by_id.get(custom_id)
            if not request or custom_id in processed:
                continue
            processed.add(custom_id)
            item_id = str(request["item_id"])
            error_text = json.dumps(payload.get("error"), ensure_ascii=False)
            self._mark_stage_failed(item_id, STAGE2_MERGE, error_text, request=request, manifest=manifest, payload=payload)
            results.append({"item_id": item_id, "status": "failed", "stage": STAGE2_MERGE, "error": error_text, "batch_id": manifest["batch_id"]})
        results.extend(self._mark_missing_batch_outputs(manifest=manifest, stage=STAGE2_MERGE, request_by_id=request_by_id, processed=processed))
        return results

    def _mark_missing_batch_outputs(
        self,
        *,
        manifest: dict[str, Any],
        stage: str,
        request_by_id: dict[str, dict[str, Any]],
        processed: set[str],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        batch_id = str(manifest.get("batch_id") or "")
        for custom_id, request in request_by_id.items():
            if custom_id in processed:
                continue
            item_id = str(request["item_id"])
            error_text = f"completed batch {batch_id} did not return output or error for {custom_id}"
            self._mark_stage_failed(item_id, stage, error_text, request=request, manifest=manifest, payload={})
            results.append({"item_id": item_id, "status": "failed", "stage": stage, "error": error_text, "batch_id": batch_id})
        return results

    def _process_failed_batch(self, manifest_path: Path, manifest: dict[str, Any], batch_payload: dict[str, Any]) -> list[dict[str, Any]]:
        error_text = json.dumps(batch_payload, ensure_ascii=False)
        results = self._process_failed_manifest_items(manifest, error_text)
        self.batch_store.move_to_completed(manifest_path)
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

    @staticmethod
    def _pending_batch_rows(item_id: str, stages: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "item_id": item_id,
                "status": "submitted",
                "stage": row["stage"],
                "batch_id": row["batch_id"],
                "reason": "pending_batch",
            }
            for row in stages.values()
        ]

    def _pending_item_stages(self) -> dict[str, dict[str, dict[str, Any]]]:
        return self.batch_store.pending_item_stages()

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
        self.batch_store.remove_items(item_ids)

    def _mark_item_failed(self, item_id: str, error: Exception) -> None:
        generated_at = utc_now_iso()
        self.db.upsert_normalized_note(
            {
                "note_id": stable_id("note", item_id),
                "item_id": item_id,
                "provider": error.provider if isinstance(error, ModelStageError) else "unknown",
                "model_name": error.model if isinstance(error, ModelStageError) else "unknown",
                "status": "failed",
                "note_json": {},
                "generated_at": generated_at,
                "updated_at": generated_at,
                "error_text": str(error),
            }
        )

    @staticmethod
    def _failed_batch_model(manifest: dict[str, Any], payload: dict[str, Any]) -> str:
        body = (payload.get("response") or {}).get("body") or {}
        return str(manifest.get("model") or body.get("model") or "unknown")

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
        model = self._failed_batch_model(manifest, payload)
        self._upsert_stage_run(
            item_id=item_id,
            stage=stage,
            status="failed",
            model=model,
            batch_id=str(manifest.get("batch_id") or ""),
            input_hash=str(request.get("input_hash") or ""),
            output_path=Path(str(request["output_path"])) if request.get("output_path") else None,
            usage_json=((payload.get("response") or {}).get("body") or {}).get("usage") or {},
            metadata_json=request.get("prompt_meta") or {},
            error_text=error_text,
        )
        self._mark_item_failed(item_id, ModelStageError(error_text, provider="dashscope_batch_file", model=model))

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
        self.db.delete_item_index_status(item_id)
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

    def _text_input(self, item: dict[str, Any]) -> tuple[Path, str]:
        item_id = str(item["item_id"])
        path = self._normalize_input_path(item_id)
        if item.get("normalize_mode") != "insights":
            return path, _sanitize_source_text_for_prompt(path.read_text(encoding="utf-8"))
        # Both transcript renderings contain every utterance. Sparse only groups timestamps.
        sparse = path.with_name("transcript_sparse.md")
        if path.name in {"transcript.md", "transcript.txt"} and sparse.is_file():
            path = sparse
        text = path.read_text(encoding="utf-8")
        if path.name in {"transcript.md", "transcript_sparse.md"}:
            _, marker, transcript = text.partition("\n## Transcript\n")
            if marker:
                text = transcript
        return path, text

    def _prepare_text(
        self, item: dict[str, Any], *, use_batch: bool
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return pending extraction requests and, only for direct writing, the complete source."""
        item_id = str(item["item_id"])
        input_path, source_text = self._text_input(item)
        text = source_text.strip()
        if not text:
            raise ValueError("normalize input is empty")
        if item.get("normalize_mode") == "insights" or len(text) <= self.settings.normalize_single_pass_chars:
            return [], text

        # Only long research needs intermediate notes. Keep its existing chunk boundaries and cache keys.
        chunks = self._split_text(source_text)
        input_hash = _sha256_text(source_text)
        provider = "dashscope_batch_file" if use_batch else self._normalize_provider_name()
        backend_config: list[str | float]
        if provider == "codex_subagent":
            model = f"{provider}:{self.settings.codex_model}"
            backend_config = [provider, self.settings.codex_reasoning_effort]
        else:
            model = self.settings.llm_model
            backend_config = [provider, self._api_base_url(), self.settings.llm_temperature]
        cache_key = _sha256_text(json.dumps(backend_config))
        requests: list[dict[str, Any]] = []
        for index, chunk_text in enumerate(chunks, start=1):
            prompt_text, prompt_meta = self._build_stage1_prompt(
                item=item,
                input_path=input_path,
                chunk_text=chunk_text,
                chunk_index=index,
                chunk_count=len(chunks),
            )
            prompt_meta["stage1_cache_key"] = cache_key
            output_path = self._stage1_chunk_path(item_id, index)
            if self._stage1_chunk_matches(
                item_id=item_id,
                prompt_hash=prompt_meta["prompt_sha256"],
                output_path=output_path,
                model=model,
                cache_key=cache_key,
            ):
                continue
            # Readiness is derived from the chunk files. Drop only unverified
            # files so a failed replacement can never be mistaken for success.
            output_path.unlink(missing_ok=True)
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
        self._write_stage1_manifest(
            item_id=item_id,
            input_path=input_path,
            input_hash=input_hash,
            chunk_count=len(chunks),
            ready=not requests,
        )
        return requests, None

    def _stage1_chunk_matches(
        self,
        *,
        item_id: str,
        prompt_hash: str,
        output_path: Path,
        model: str,
        cache_key: str,
    ) -> bool:
        run = self.db.get_normalize_stage_run(item_id, STAGE1_TEXT, prompt_hash)
        if not run or run["status"] != "succeeded" or run["model"] != model or run["output_path"] != str(output_path):
            return False
        if not output_path.is_file():
            return False
        metadata = run["metadata_json"]
        # Older artifacts lack a verified execution fingerprint and digest.
        return (
            metadata.get("stage1_cache_key") == cache_key
            and metadata.get("stage1_content_sha256") == sha256_file(output_path)
        )

    def _record_stage1_chunk(
        self,
        request: dict[str, Any],
        *,
        content: str,
        model: str,
        usage_json: dict[str, Any],
        metadata_json: dict[str, Any],
        batch_id: str | None = None,
    ) -> None:
        output_path = Path(request["output_path"])
        stored_content = content.strip() + "\n"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = output_path.with_name(f".{output_path.name}.{uuid4().hex}.tmp")
        try:
            temp_path.write_bytes(stored_content.encode("utf-8"))
            temp_path.replace(output_path)
        finally:
            temp_path.unlink(missing_ok=True)
        self._upsert_stage_run(
            item_id=str(request["item_id"]),
            stage=STAGE1_TEXT,
            status="succeeded",
            model=model,
            batch_id=batch_id,
            input_hash=str(request["input_hash"]),
            output_path=output_path,
            usage_json=usage_json,
            metadata_json={
                **metadata_json,
                **(request.get("prompt_meta") or {}),
                "stage1_content_sha256": _sha256_text(stored_content),
            },
        )

    def _build_stage2_batch_request(
        self,
        item: dict[str, Any],
        *,
        text_state: dict[str, Any],
        visual_state: dict[str, Any],
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        direct = text_state.get("direct")
        text = direct if direct is not None else self._read_stage1_notes(item_id)
        prompt_text, prompt_meta = self._build_stage2_prompt(
            item=item,
            text=text,
            visual_state=visual_state,
        )
        output_path = item_paths(self.paths, item_id).normalized_dir / "model_note.md"
        return {
            "custom_id": f"{item_id}::{STAGE2_MERGE}",
            "item_id": item_id,
            "title": str(item.get("title") or ""),
            "chunk_index": None,
            "chunk_count": text_state.get("chunk_count"),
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
        return build_stage1_prompt(
            item=item,
            input_path=input_path,
            chunk_text=chunk_text,
            chunk_index=chunk_index,
            chunk_count=chunk_count,
        )

    def _build_stage2_prompt(
        self,
        *,
        item: dict[str, Any],
        text: WritingInput,
        visual_state: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        if isinstance(text, str):
            if item.get("normalize_mode") == "insights":
                return insights_prompt(item, text, visual=visual_state.get("content") or "")
            return build_stage2_prompt(item=item, source_text=text, visual_state=visual_state)
        return build_stage2_prompt(item=item, stage1_notes=text, visual_state=visual_state)

    def _stage1_state(self, item: dict[str, Any]) -> dict[str, Any]:
        return stage1_state(self.paths, str(item["item_id"]))

    def _visual_state(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        paths = item_paths(self.paths, item_id)
        visual_path = paths.extracted_dir / "visual" / "vision_notes.md"
        if str(item.get("source_type") or "") not in VIDEO_SOURCE_TYPES:
            return {"ready": True, "status": "skipped_no_video", "content": "", "path": None}
        if visual_path.exists():
            metadata = self._visual_terminal_metadata(paths.extracted_dir / "visual")
            return {
                "ready": True,
                "status": metadata.get("status") or "succeeded",
                "content": visual_path.read_text(encoding="utf-8"),
                "path": str(visual_path),
                "usage": metadata.get("usage") or {},
                "cost": metadata.get("cost") or {},
            }
        try:
            return self._ensure_visual_state(item)
        except Exception as exc:  # noqa: BLE001
            self._upsert_stage_run(
                item_id=item_id,
                stage="visual",
                status="failed",
                model=exc.model if isinstance(exc, ModelStageError) else "unknown",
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
        if status in {"skipped_no_video", "skipped_no_raw_video", "skipped_disabled", "disabled"}:
            return {"ready": True, "status": status, "content": "", "path": str(path) if path else None, "usage": result.get("usage") or {}}
        if status in {"succeeded", "cached", "no_candidate_frames", "no_resolved_selected_frames"} and path and path.exists():
            metadata = self._visual_terminal_metadata(path.parent)
            return {
                "ready": True,
                "status": metadata.get("status") or status,
                "content": path.read_text(encoding="utf-8"),
                "path": str(path),
                "usage": result.get("usage") or metadata.get("usage") or {},
                "cost": result.get("cost") or metadata.get("cost") or {},
            }
        raise RuntimeError(f"visual extraction did not produce usable notes: {status}")

    def _visual_terminal_metadata(self, visual_dir: Path) -> dict[str, Any]:
        metadata: dict[str, Any] = {"status": "succeeded", "usage": {}, "cost": {}}
        notes_json = visual_dir / "vision_notes.json"
        if notes_json.exists():
            try:
                payload = json.loads(notes_json.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict) and payload.get("status"):
                metadata["status"] = payload.get("status")
        cost_json = visual_dir / "visual_cost.json"
        if cost_json.exists():
            try:
                cost_payload = json.loads(cost_json.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                cost_payload = {}
            if isinstance(cost_payload, dict):
                metadata["cost"] = cost_payload
                metadata["usage"] = cost_payload.get("total") or {}
                if cost_payload.get("status") and metadata["status"] == "succeeded":
                    metadata["status"] = cost_payload.get("status")
        return metadata

    def _public_visual_state(self, visual_state: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": visual_state.get("status"),
            "path": visual_state.get("path"),
            "usage": visual_state.get("usage") or {},
            "cost": visual_state.get("cost") or {},
        }

    def _split_text(self, text: str) -> list[str]:
        return split_text(text, normalize_chunk_chars=self.settings.normalize_chunk_chars)

    def _stage1_dir(self, item_id: str) -> Path:
        return stage1_dir(self.paths, item_id)

    def _stage1_manifest_path(self, item_id: str) -> Path:
        return stage1_manifest_path(self.paths, item_id)

    def _stage1_chunk_path(self, item_id: str, index: int) -> Path:
        return stage1_chunk_path(self.paths, item_id, index)

    def _write_stage1_manifest(
        self, *, item_id: str, input_path: Path, input_hash: str, chunk_count: int, ready: bool
    ) -> None:
        write_stage1_manifest(
            self.paths,
            item_id=item_id,
            input_path=input_path,
            input_hash=input_hash,
            chunk_count=chunk_count,
            ready=ready,
        )

    def _write_ready_stage1_manifests(self, batch_manifest: dict[str, Any]) -> None:
        write_ready_stage1_manifests(self.paths, batch_manifest)

    def _read_stage1_notes(self, item_id: str) -> list[dict[str, Any]]:
        return read_stage1_notes(self.paths, item_id)

    def _iter_batch_output_payloads(self, file_id: str) -> list[dict[str, Any]]:
        text = self._download_file_text(file_id)
        rows: list[dict[str, Any]] = []
        for line in text.splitlines():
            if line.strip():
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise ValueError(f"invalid JSONL object in normalize batch file {file_id}")
                rows.append(payload)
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
        return dict(self.llm_client.chat_completion(prompt_text, model=model))

    def _normalize_input_path(self, item_id: str) -> Path:
        return normalize_input_path(self.paths, item_id)

    def _upload_batch_file(self, request_file: Path) -> str:
        return self.llm_client.upload_batch_file(request_file)

    def _create_batch(self, input_file_id: str) -> dict[str, Any]:
        return dict(self.llm_client.create_batch(input_file_id))

    def _get_batch(self, batch_id: str) -> dict[str, Any]:
        return dict(self.llm_client.get_batch(batch_id))

    def _download_file_text(self, file_id: str) -> str:
        return self.llm_client.download_file_text(file_id)

    def _api_base_url(self) -> str:
        return self.llm_client.api_base_url()

    def _batch_root(self) -> Path:
        return self.batch_store.pending_dir()

    def _completed_manifest_path(self, name: str) -> Path:
        return self.batch_store.completed_manifest_path(name)

    def _validate_config(self) -> None:
        if self.settings.normalize_backend not in {"openai_compatible", "codex_subagent"}:
            raise RuntimeError(
                "KB_NORMALIZE_BACKEND must be one of: openai_compatible, codex_subagent"
            )
        if self.settings.normalize_backend == "codex_subagent":
            return
        self._validate_openai_compatible_config(context="kb normalize")

    def _validate_openai_compatible_config(self, *, context: str) -> None:
        if not self.settings.llm_base_url:
            raise RuntimeError(f"KB_LLM_BASE_URL is required for {context}")
        if not self.settings.llm_api_key:
            raise RuntimeError(f"KB_LLM_API_KEY is required for {context}")
        parsed = urlparse(self.settings.llm_base_url)
        host = parsed.netloc.lower()
        path = parsed.path
        if host.endswith(".maas.aliyuncs.com") and "compatible-mode" not in path:
            raise RuntimeError(
                "KB_LLM_BASE_URL must use the DashScope OpenAI-compatible base URL, "
                "for example: https://dashscope.aliyuncs.com/compatible-mode/v1. "
                "Do not use apiHost or an internal *.maas.aliyuncs.com endpoint."
            )

    def _normalize_provider_name(self) -> str:
        if self.settings.normalize_backend == "codex_subagent":
            return "codex_subagent"
        return "openai_compatible_chat"

    def _log_batch_payload(self, phase: str, batch_id: str, batch_payload: dict[str, Any]) -> None:
        logger.info(
            "normalize batch %s batch_id=%s payload=%s",
            phase,
            batch_id,
            json.dumps(batch_payload, ensure_ascii=False, sort_keys=True),
        )
