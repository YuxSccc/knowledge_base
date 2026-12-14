from __future__ import annotations

from typing import Any


def item_health(
    item: dict[str, Any],
    note: dict[str, Any] | None,
    index_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    item_status = str(item.get("status") or "")
    normalized_status = str((note or {}).get("status") or "missing")
    error = str((note or {}).get("error_text") or "")
    if normalized_status == "succeeded":
        index_state = str((index_status or {}).get("status") or "")
        index_error = str((index_status or {}).get("error_text") or "")
        note_updated_at = str((note or {}).get("updated_at") or "")
        indexed_note_updated_at = str((index_status or {}).get("note_updated_at") or "")
        if index_state == "succeeded" and (not note_updated_at or indexed_note_updated_at == note_updated_at):
            return {"status": "ok", "label": "Ready", "reason": "", "can_resume": False}
        if index_state == "failed":
            return {
                "status": "error",
                "label": "Index failed",
                "reason": index_error or "index failed",
                "can_resume": True,
            }
        reason = "normalized note is newer than the local index" if index_state == "succeeded" else "normalized note has not been indexed"
        return {"status": "warn", "label": "Needs index", "reason": reason, "can_resume": True}
    if item_status == "indexed":
        return {"status": "ok", "label": "Ready", "reason": "", "can_resume": False}
    if item_status in {"unavailable", "ignored"}:
        return {
            "status": "error",
            "label": "Source unavailable",
            "reason": error or "source was marked unavailable; retry may require permission or a valid login",
            "can_resume": True,
        }
    if item_status == "failed":
        return {"status": "error", "label": "Ingest failed", "reason": error or "ingest failed", "can_resume": True}
    if normalized_status == "failed":
        return {"status": "error", "label": "Normalize failed", "reason": error or "normalize failed", "can_resume": True}
    if item_status == "downloaded":
        return {"status": "warn", "label": "Needs extract", "reason": "raw file exists but extracted text is not complete", "can_resume": True}
    if normalized_status == "missing":
        return {"status": "warn", "label": "Needs normalize", "reason": "normalized note is missing", "can_resume": True}
    return {"status": "warn", "label": "Incomplete", "reason": f"item={item_status}, normalize={normalized_status}", "can_resume": True}
