"""Decide what a saved item needs from metadata alone. Never probe files while listing the library."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

Stage = Literal["extract", "normalize", "classify_series", "index"]


class ItemHealth(TypedDict):
    status: Literal["ok", "warn", "error"]
    label: str
    reason: str
    can_resume: bool
    resume_from: Stage | None


def _health(
    status: Literal["ok", "warn", "error"], label: str, reason: str, resume_from: Stage | None
) -> ItemHealth:
    return {
        "status": status, "label": label, "reason": reason,
        "can_resume": resume_from is not None, "resume_from": resume_from,
    }


def local_index_status(record: dict[str, Any] | None) -> dict[str, Any] | None:
    return record if record and record.get("backend", "sqlite") == "sqlite" else None


def item_health(
    item: dict[str, Any],
    note: dict[str, Any] | None,
    index_status: dict[str, Any] | None = None,
) -> ItemHealth:
    item_status = item.get("status")
    note = note or {}
    error = str(note.get("error_text") or "")
    if note.get("status") == "succeeded":
        index = local_index_status(index_status) or {}
        if index.get("status") == "succeeded":
            if not note.get("updated_at") or index.get("note_updated_at") == note["updated_at"]:
                return _health("ok", "Ready", "", None)
            return _health("warn", "Needs index", "normalized note is newer than the local index", "index")
        if index.get("status") == "failed":
            return _health("error", "Index failed", index.get("error_text") or "index failed", "index")
        return _health("warn", "Needs index", "normalized note has not been indexed", "index")

    if item_status == "indexed":
        return _health("ok", "Ready", "", None)
    if item_status in {"unavailable", "ignored"}:
        reason = error or "source was marked unavailable; retry may require permission or a valid login"
        return _health("error", "Source unavailable", reason, "extract")
    if item_status == "failed":
        return _health("error", "Ingest failed", error or "ingest failed", "extract")
    if item_status == "downloaded":
        return _health("warn", "Needs extract", "raw file exists but extracted text is not complete", "extract")
    if item_status not in {"transcribed", "extracted", "normalized"}:
        return _health("warn", "Needs extract", "extraction has not completed", "extract")
    if note.get("status") == "failed":
        return _health("error", "Normalize failed", error or "normalize failed", "normalize")
    if note.get("status") == "submitted":
        return _health("warn", "Normalize pending", "normalization batch has been submitted", "normalize")
    return _health("warn", "Needs normalize", "normalized note is missing", "normalize")
