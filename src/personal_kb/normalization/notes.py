from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

from ..config import AppPaths
from ..db import Database
from ..note_adapter import is_v3_structured_note
from ..storage import item_paths, stable_id, write_json
from ..utils import utc_now_iso
from .artifacts import stage1_dir
from .backends import ModelStageError

logger = logging.getLogger(__name__)


class NormalizedNoteStore:
    """Keep note files and their SQLite records together under the caller's item lock."""

    def __init__(self, *, paths: AppPaths, db: Database) -> None:
        self.paths = paths
        self.db = db

    def has_recoverable_file(self, item_id: str) -> bool:
        path = item_paths(self.paths, item_id).normalized_dir / "structured_note.json"
        return is_v3_structured_note(_read_local_json(path))

    def reuse(self, item_id: str, *, default_model: str) -> dict[str, Any] | None:
        """Return the result for an existing V3 note, or None if a model run is needed."""
        existing = self.db.get_normalized_note(item_id) or {}
        directory = item_paths(self.paths, item_id).normalized_dir
        structured = directory / "structured_note.json"
        if existing.get("status") == "succeeded" and is_v3_structured_note(existing.get("note_json")):
            # Rebuilding just the file preserves the note revision and its index.
            if not structured.exists():
                write_json(structured, existing["note_json"])
            return {"item_id": item_id, "status": "skipped", "reason": "already_normalized_v3"}

        canonical = _read_local_json(structured)
        if not is_v3_structured_note(canonical):
            return None
        raw = _read_local_json(directory / "raw_model_output.json")
        provider = str(raw.get("provider") or existing.get("provider") or "local_recovery")
        model = str(raw.get("model") or raw.get("model_name") or existing.get("model_name") or default_model)
        generated_at = str(raw.get("generated_at") or existing.get("generated_at") or utc_now_iso())
        if not raw:
            raw = {"provider": provider, "model": model, "generated_at": generated_at, "recovered_from_disk": True}
        self.publish(
            item_id=item_id,
            canonical=canonical,
            raw_payload=raw,
            provider=provider,
            model_name=model,
            generated_at=generated_at,
        )
        logger.info("normalize recovered local v3 note item_id=%s provider=%s model=%s", item_id, provider, model)
        return {
            "item_id": item_id,
            "status": "recovered",
            "reason": "existing_local_v3_note",
            "provider": provider,
            "model": model,
        }

    def publish(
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
        directory = item_paths(self.paths, item_id).normalized_dir
        write_json(directory / "structured_note.json", canonical)
        write_json(directory / "raw_model_output.json", raw_payload)
        if model_note_text is not None:
            (directory / "model_note.md").write_text(model_note_text.strip() + "\n", encoding="utf-8")
        note = self._save(
            item_id,
            status="succeeded",
            provider=provider,
            model_name=model_name,
            generated_at=generated_at,
            note_json=canonical,
        )
        self.db.delete_item_index_status(item_id)
        return note

    def update_metadata(self, *, snapshot: dict[str, Any], note_json: dict[str, Any]) -> bool:
        """Only replace the file if the classified revision is still current."""
        if not self.db.update_normalized_note_json(snapshot=snapshot, note_json=note_json, updated_at=utc_now_iso()):
            return False
        write_json(item_paths(self.paths, snapshot["item_id"]).normalized_dir / "structured_note.json", note_json)
        return True

    def mark_submitted(self, item_id: str, *, stage: str, batch_id: str, model: str, submitted_at: str) -> None:
        self._save(
            item_id,
            status="submitted",
            provider="dashscope_batch_file",
            model_name=model,
            generated_at=submitted_at,
            note_json={"stage": stage, "batch_id": batch_id},
        )

    def write_failed_raw_output(self, *, item_id: str, raw_payload: dict[str, Any]) -> None:
        write_json(item_paths(self.paths, item_id).normalized_dir / "raw_model_output.json", raw_payload)

    def mark_failed(self, item_id: str, error: Exception) -> None:
        self._save(
            item_id,
            status="failed",
            provider=error.provider if isinstance(error, ModelStageError) else "unknown",
            model_name=error.model if isinstance(error, ModelStageError) else "unknown",
            generated_at=utc_now_iso(),
            note_json={},
            error_text=str(error),
        )

    def _save(
        self,
        item_id: str,
        *,
        status: str,
        provider: str,
        model_name: str,
        generated_at: str,
        note_json: dict[str, Any],
        error_text: str | None = None,
    ) -> dict[str, Any]:
        note = {
            "note_id": stable_id("note", item_id),
            "item_id": item_id,
            "provider": provider,
            "model_name": model_name,
            "status": status,
            "note_json": note_json,
            "generated_at": generated_at,
            "updated_at": generated_at,
            "error_text": error_text,
        }
        self.db.upsert_normalized_note(note)
        return note

    def delete(self, item_id: str) -> bool:
        """Clear local outputs and stage runs even if there is no note row to count."""
        directory = item_paths(self.paths, item_id).normalized_dir
        for name in ("structured_note.json", "raw_model_output.json", "model_note.md"):
            (directory / name).unlink(missing_ok=True)
        chunks = stage1_dir(self.paths, item_id)
        if chunks.exists():
            shutil.rmtree(chunks)
        self.db.delete_normalize_stage_runs(item_id)
        if not self.db.get_normalized_note(item_id):
            return False
        self.db.delete_normalized_note(item_id)
        return True


def _read_local_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        logger.warning("normalize ignored invalid local JSON path=%s", path)
        return {}
    return payload if isinstance(payload, dict) else {}
