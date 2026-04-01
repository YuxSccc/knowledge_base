from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import AppPaths, Settings
from .db import Database
from .note_adapter import canonicalize_structured_note
from .storage import item_paths, stable_id, write_json
from .utils import utc_now_iso

logger = logging.getLogger(__name__)

PROMPT_PLACEHOLDER = "<在这里粘贴 transcript_sparse.md、transcript.md 或 transcript.txt 全文>"
BATCH_TOOL_DIR = "normalize_batches"


def _extract_json_slice(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found in model response")
    return cleaned[start : end + 1]


def _repair_json_string_literals(text: str) -> str:
    result: list[str] = []
    in_string = False
    escape = False
    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if not in_string:
            result.append(ch)
            if ch == '"':
                in_string = True
                escape = False
            idx += 1
            continue

        if escape:
            result.append(ch)
            escape = False
            idx += 1
            continue

        if ch == "\\":
            result.append(ch)
            escape = True
            idx += 1
            continue

        if ch == '"':
            lookahead = idx + 1
            while lookahead < length and text[lookahead] in " \t\r\n":
                lookahead += 1
            if lookahead >= length or text[lookahead] in {",", ":", "}", "]"}:
                result.append(ch)
                in_string = False
            else:
                result.append("'")
            idx += 1
            continue

        if ord(ch) < 0x20:
            result.append(" ")
            idx += 1
            continue

        result.append(ch)
        idx += 1
    return "".join(result)


def _sanitize_source_text_for_prompt(text: str) -> str:
    return text.replace('"', "'")


def extract_json_object(text: str) -> dict[str, Any]:
    raw_slice = _extract_json_slice(text)
    try:
        return json.loads(raw_slice)
    except json.JSONDecodeError:
        repaired = _repair_json_string_literals(raw_slice)
        return json.loads(repaired)


class NormalizationService:
    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db

    def normalize_items(self, items: list[dict[str, Any]], *, use_batch: bool = False) -> list[dict[str, Any]]:
        self._validate_config()
        results = self._collect_batch_updates()
        updated_item_ids = {str(row["item_id"]) for row in results if row.get("item_id")}
        pending_item_map = self._pending_item_batches()

        to_submit: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            if item_id in updated_item_ids:
                continue
            existing = self.db.get_normalized_note(item_id)
            file_path = item_paths(self.paths, item_id).normalized_dir / "structured_note.json"
            if existing and existing.get("status") == "succeeded" and file_path.exists():
                results.append({"item_id": item_id, "status": "skipped", "reason": "already_normalized"})
                continue
            recovered = self._recover_local_note_if_present(item_id, existing=existing)
            if recovered is not None:
                if item_id in pending_item_map:
                    self._remove_items_from_pending_manifests([item_id])
                results.append(
                    {
                        "item_id": item_id,
                        "status": "recovered",
                        "reason": "existing_local_note",
                        "provider": recovered["provider"],
                        "model": recovered["model_name"],
                    }
                )
                continue
            recovered_from_raw = self._recover_failed_raw_output_if_present(item=item, existing=existing)
            if recovered_from_raw is not None:
                if item_id in pending_item_map:
                    self._remove_items_from_pending_manifests([item_id])
                results.append(
                    {
                        "item_id": item_id,
                        "status": "recovered",
                        "reason": "existing_failed_raw_output",
                        "provider": recovered_from_raw["provider"],
                        "model": recovered_from_raw["model_name"],
                    }
                )
                continue
            if use_batch and item_id in pending_item_map:
                pending = pending_item_map[item_id]
                results.append(
                    {
                        "item_id": item_id,
                        "status": "submitted",
                        "batch_id": pending["batch_id"],
                        "reason": "pending_batch",
                    }
                )
                continue
            if use_batch:
                to_submit.append(item)
                continue
            try:
                if item_id in pending_item_map:
                    self._remove_items_from_pending_manifests([item_id])
                note = self._normalize_item_sync(item)
                results.append(
                    {
                        "item_id": item_id,
                        "status": "normalized",
                        "provider": note["provider"],
                        "model": note["model_name"],
                    }
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("normalize failed item_id=%s", item_id)
                generated_at = utc_now_iso()
                self.db.upsert_normalized_note(
                    {
                        "note_id": stable_id("note", item_id),
                        "item_id": item_id,
                        "provider": "openai_compatible",
                        "model_name": self.settings.llm_model,
                        "status": "failed",
                        "note_json": {},
                        "generated_at": generated_at,
                        "updated_at": generated_at,
                        "error_text": str(exc),
                    }
                )
                results.append({"item_id": item_id, "status": "failed", "error": str(exc)})

        if not to_submit:
            return results

        batch_id, _manifest_path = self._submit_batch(to_submit)
        for item in to_submit:
            results.append(
                {
                    "item_id": str(item["item_id"]),
                    "status": "submitted",
                    "batch_id": batch_id,
                    "model": self.settings.llm_model,
                    "provider": "dashscope_batch_file",
                }
            )
        return results

    def _normalize_item_sync(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        prompt_text, prompt_meta = self._build_prompt_request(item)
        logger.info(
            "normalize sync prompt item_id=%s source=%s chars=%s sha256=%s input_path=%s",
            item_id,
            prompt_meta["prompt_source"],
            prompt_meta["prompt_chars"],
            prompt_meta["prompt_sha256"],
            prompt_meta.get("input_path") or "",
        )
        response_payload = self._chat_completion(prompt_text)
        generated_at = utc_now_iso()
        try:
            content = str(response_payload["choices"][0]["message"]["content"])
            parsed = extract_json_object(content)
            canonical = canonicalize_structured_note(parsed, item=item, generated_at=generated_at)
        except Exception as exc:  # noqa: BLE001
            self._write_failed_raw_output(
                item_id=item_id,
                raw_payload={
                    "provider": "openai_compatible_chat",
                    "model": self.settings.llm_model,
                    "generated_at": generated_at,
                    "request_metadata": prompt_meta,
                    "response_payload": response_payload,
                    "error": str(exc),
                },
            )
            raise
        return self._persist_normalized_note(
            item_id=item_id,
            canonical=canonical,
            raw_payload={
                "provider": "openai_compatible_chat",
                "model": self.settings.llm_model,
                "generated_at": generated_at,
                "request_metadata": prompt_meta,
                "response_payload": response_payload,
            },
            provider="openai_compatible_chat",
            model_name=self.settings.llm_model,
            generated_at=generated_at,
        )

    def delete_notes(self, item_ids: list[str]) -> dict[str, Any]:
        removed = 0
        for item_id in item_ids:
            paths = item_paths(self.paths, item_id)
            for name in ["structured_note.json", "raw_model_output.json"]:
                target = paths.normalized_dir / name
                if target.exists():
                    target.unlink()
            if self.db.get_normalized_note(item_id):
                self.db.delete_normalized_note(item_id)
                removed += 1
        self._remove_items_from_pending_manifests(item_ids)
        return {"status": "deleted", "item_ids": item_ids, "count": removed}

    def _submit_batch(self, items: list[dict[str, Any]]) -> tuple[str, Path]:
        batch_root = self._batch_root()
        batch_root.mkdir(parents=True, exist_ok=True)
        submitted_at = utc_now_iso()
        batch_request_id = stable_id("batchreq", f"{submitted_at}:{len(items)}", length=24)
        request_file = batch_root / f"{batch_request_id}.jsonl"
        manifest_file = batch_root / f"{batch_request_id}.json"

        try:
            with request_file.open("w", encoding="utf-8") as handle:
                for item in items:
                    item_id = str(item["item_id"])
                    prompt_text, prompt_meta = self._build_prompt_request(item)
                    logger.info(
                        "normalize batch prompt item_id=%s source=%s chars=%s sha256=%s input_path=%s",
                        item_id,
                        prompt_meta["prompt_source"],
                        prompt_meta["prompt_chars"],
                        prompt_meta["prompt_sha256"],
                        prompt_meta.get("input_path") or "",
                    )
                    body = {
                        "model": self.settings.llm_model,
                        "messages": [{"role": "user", "content": prompt_text}],
                        "temperature": self.settings.llm_temperature,
                        "enable_thinking": False,
                    }
                    line = {
                        "custom_id": item_id,
                        "method": "POST",
                        "url": "/v1/chat/completions",
                        "body": body,
                    }
                    handle.write(json.dumps(line, ensure_ascii=False) + "\n")
        except Exception:
            if request_file.exists():
                request_file.unlink()
            raise

        input_file_id = self._upload_batch_file(request_file)
        batch_payload = self._create_batch(input_file_id)
        batch_id = str(batch_payload["id"])
        manifest = {
            "batch_id": batch_id,
            "request_file": str(request_file),
            "input_file_id": input_file_id,
            "submitted_at": submitted_at,
            "model": self.settings.llm_model,
            "status": str(batch_payload.get("status") or "submitted"),
            "items": [{"item_id": str(item["item_id"]), "title": str(item["title"])} for item in items],
        }
        write_json(manifest_file, manifest)
        for item in items:
            item_id = str(item["item_id"])
            self.db.upsert_normalized_note(
                {
                    "note_id": stable_id("note", item_id),
                    "item_id": item_id,
                    "provider": "dashscope_batch_file",
                    "model_name": self.settings.llm_model,
                    "status": "submitted",
                    "note_json": {"batch_id": batch_id},
                    "generated_at": submitted_at,
                    "updated_at": submitted_at,
                    "error_text": None,
                }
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
        results: list[dict[str, Any]] = []
        output_file_id = batch_payload.get("output_file_id")
        error_file_id = batch_payload.get("error_file_id")
        processed_item_ids: set[str] = set()

        if output_file_id:
            output_text = self._download_file_text(str(output_file_id))
            for line in output_text.splitlines():
                if not line.strip():
                    continue
                payload = json.loads(line)
                item_id = str(payload.get("custom_id") or "")
                if not item_id:
                    continue
                processed_item_ids.add(item_id)
                try:
                    content = str(payload["response"]["body"]["choices"][0]["message"]["content"])
                    item = self.db.get_item(item_id)
                    if not item:
                        continue
                    generated_at = utc_now_iso()
                    parsed = extract_json_object(content)
                    canonical = canonicalize_structured_note(parsed, item=item, generated_at=generated_at)
                    self._persist_normalized_note(
                        item_id=item_id,
                        canonical=canonical,
                        raw_payload={
                            "provider": "dashscope_batch_file",
                            "model": self.settings.llm_model,
                            "generated_at": generated_at,
                            "batch_id": manifest["batch_id"],
                            "response_payload": payload,
                        },
                        provider="dashscope_batch_file",
                        model_name=self.settings.llm_model,
                        generated_at=generated_at,
                    )
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "normalized",
                            "provider": "dashscope_batch_file",
                            "model": self.settings.llm_model,
                            "batch_id": manifest["batch_id"],
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.exception("failed to process normalize batch output item_id=%s", item_id)
                    self._write_failed_raw_output(
                        item_id=item_id,
                        raw_payload={
                            "provider": "dashscope_batch_file",
                            "model": self.settings.llm_model,
                            "generated_at": utc_now_iso(),
                            "batch_id": manifest["batch_id"],
                            "response_payload": payload,
                            "error": str(exc),
                        },
                    )
                    self._mark_item_failed(item_id, str(exc))
                    results.append({"item_id": item_id, "status": "failed", "error": str(exc), "batch_id": manifest["batch_id"]})

        if error_file_id:
            error_text = self._download_file_text(str(error_file_id))
            for line in error_text.splitlines():
                if not line.strip():
                    continue
                payload = json.loads(line)
                item_id = str(payload.get("custom_id") or "")
                if not item_id or item_id in processed_item_ids:
                    continue
                error_message = json.dumps(payload.get("error"), ensure_ascii=False)
                self._mark_item_failed(item_id, error_message)
                results.append({"item_id": item_id, "status": "failed", "error": error_message, "batch_id": manifest["batch_id"]})

        manifest_path.rename(self._completed_manifest_path(manifest_path.name))
        return results

    def _process_failed_batch(
        self,
        manifest_path: Path,
        manifest: dict[str, Any],
        batch_payload: dict[str, Any],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        error_text = json.dumps(batch_payload, ensure_ascii=False)
        for item in manifest.get("items", []):
            item_id = str(item["item_id"])
            self._mark_item_failed(item_id, error_text)
            results.append({"item_id": item_id, "status": "failed", "error": error_text, "batch_id": manifest["batch_id"]})
        manifest_path.rename(self._completed_manifest_path(manifest_path.name))
        return results

    def _pending_item_batches(self) -> dict[str, dict[str, Any]]:
        mapping: dict[str, dict[str, Any]] = {}
        for manifest_path in sorted(self._batch_root().glob("*.json")):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            batch_id = str(manifest["batch_id"])
            for item in manifest.get("items", []):
                mapping[str(item["item_id"])] = {
                    "batch_id": batch_id,
                    "manifest_path": str(manifest_path),
                    "items": manifest.get("items", []),
                }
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

    def _mark_item_failed(self, item_id: str, error_text: str) -> None:
        generated_at = utc_now_iso()
        self.db.upsert_normalized_note(
            {
                "note_id": stable_id("note", item_id),
                "item_id": item_id,
                "provider": "dashscope_batch_file",
                "model_name": self.settings.llm_model,
                "status": "failed",
                "note_json": {},
                "generated_at": generated_at,
                "updated_at": generated_at,
                "error_text": error_text,
            }
        )

    def _persist_normalized_note(
        self,
        *,
        item_id: str,
        canonical: dict[str, Any],
        raw_payload: dict[str, Any],
        provider: str,
        model_name: str,
        generated_at: str,
    ) -> dict[str, Any]:
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        write_json(paths.normalized_dir / "structured_note.json", canonical)
        write_json(paths.normalized_dir / "raw_model_output.json", raw_payload)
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

    def _recover_local_note_if_present(
        self,
        item_id: str,
        *,
        existing: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        paths = item_paths(self.paths, item_id)
        structured_path = paths.normalized_dir / "structured_note.json"
        if not structured_path.exists():
            return None
        try:
            canonical = json.loads(structured_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("normalize local recovery skipped invalid structured note item_id=%s", item_id)
            return None

        raw_path = paths.normalized_dir / "raw_model_output.json"
        raw_payload: dict[str, Any]
        if raw_path.exists():
            try:
                raw_payload = json.loads(raw_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                logger.warning("normalize local recovery ignored invalid raw model output item_id=%s", item_id)
                raw_payload = {}
        else:
            raw_payload = {}

        provider = str(
            raw_payload.get("provider")
            or (existing or {}).get("provider")
            or "local_recovery"
        )
        model_name = str(
            raw_payload.get("model")
            or raw_payload.get("model_name")
            or (existing or {}).get("model_name")
            or self.settings.llm_model
        )
        generated_at = str(
            raw_payload.get("generated_at")
            or (existing or {}).get("generated_at")
            or utc_now_iso()
        )
        if not raw_payload:
            raw_payload = {
                "provider": provider,
                "model": model_name,
                "generated_at": generated_at,
                "recovered_from_disk": True,
            }

        logger.info(
            "normalize recovered local note item_id=%s provider=%s model=%s",
            item_id,
            provider,
            model_name,
        )
        return self._persist_normalized_note(
            item_id=item_id,
            canonical=canonical,
            raw_payload=raw_payload,
            provider=provider,
            model_name=model_name,
            generated_at=generated_at,
        )

    def _recover_failed_raw_output_if_present(
        self,
        *,
        item: dict[str, Any],
        existing: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        item_id = str(item["item_id"])
        paths = item_paths(self.paths, item_id)
        structured_path = paths.normalized_dir / "structured_note.json"
        raw_path = paths.normalized_dir / "raw_model_output.json"
        if structured_path.exists() or not raw_path.exists():
            return None
        try:
            raw_payload = json.loads(raw_path.read_text(encoding="utf-8"))
            response_payload = raw_payload.get("response_payload") or {}
            content = response_payload["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                return None
            generated_at = str(raw_payload.get("generated_at") or utc_now_iso())
            parsed = extract_json_object(content)
            canonical = canonicalize_structured_note(parsed, item=item, generated_at=generated_at)
        except Exception:
            return None

        provider = str(
            raw_payload.get("provider")
            or (existing or {}).get("provider")
            or "openai_compatible"
        )
        model_name = str(
            raw_payload.get("model")
            or raw_payload.get("model_name")
            or (existing or {}).get("model_name")
            or self.settings.llm_model
        )
        logger.info(
            "normalize recovered failed raw output item_id=%s provider=%s model=%s",
            item_id,
            provider,
            model_name,
        )
        return self._persist_normalized_note(
            item_id=item_id,
            canonical=canonical,
            raw_payload=raw_payload,
            provider=provider,
            model_name=model_name,
            generated_at=generated_at,
        )

    def _build_prompt_request(self, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if self.settings.llm_debug_prompt:
            prompt_text = self.settings.llm_debug_prompt
            return prompt_text, {
                "prompt_source": "debug_env",
                "prompt_chars": len(prompt_text),
                "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
                "input_path": None,
                "input_chars": 0,
                "template_path": None,
                "template_chars": 0,
            }
        prompt_template = (self.root / "prompt").read_text(encoding="utf-8")
        input_path = self._normalize_input_path(str(item["item_id"]))
        source_text = _sanitize_source_text_for_prompt(input_path.read_text(encoding="utf-8"))
        prompt_text = prompt_template.replace(PROMPT_PLACEHOLDER, source_text)
        return prompt_text, {
            "prompt_source": "prompt_file",
            "prompt_chars": len(prompt_text),
            "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
            "input_path": str(input_path),
            "input_chars": len(source_text),
            "template_path": str((self.root / "prompt").resolve()),
            "template_chars": len(prompt_template),
        }

    def _chat_completion(self, prompt_text: str) -> dict[str, Any]:
        response = httpx.post(
            f"{self._api_base_url()}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.llm_model,
                "messages": [{"role": "user", "content": prompt_text}],
                "temperature": self.settings.llm_temperature,
                "enable_thinking": False,
            },
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        logger.info(
            "normalize sync completion response id=%s usage=%s",
            payload.get("id"),
            json.dumps(payload.get("usage", {}), ensure_ascii=False, sort_keys=True),
        )
        return payload

    def _normalize_input_path(self, item_id: str) -> Path:
        paths = item_paths(self.paths, item_id)
        candidates = [
            paths.extracted_dir / "transcript_sparse.md",
            paths.extracted_dir / "transcript.md",
            paths.extracted_dir / "source_text.md",
            paths.extracted_dir / "transcript.txt",
            paths.extracted_dir / "source_text.txt",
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
