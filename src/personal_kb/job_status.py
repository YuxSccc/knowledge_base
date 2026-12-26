"""Interpret stage results once for dispatch, progress and retry selection."""

from __future__ import annotations

from typing import Any, Literal

from .item_status import ItemHealth, Stage

STAGES: tuple[Stage, ...] = ("extract", "normalize", "classify_series", "index")
_FAILURES = {"failed", "rejected", "blocked", "unavailable", "skipped_unavailable", "submitted", "pending_batch"}
_STOP_REASONS = {"item_deleted", "normalized_note_changed"}
_MISSING = {"item_not_ready", "missing_supported_normalized_note", "missing_normalized_note", "invalid_note_json"}


def enabled_stages(options: dict[str, bool]) -> list[Stage]:
    return [stage for stage in STAGES if options.get(stage, True)]


def resume_start(health: ItemHealth, failed_stage: str | None) -> Stage | None:
    """The current revision takes priority over an older job's failure.

    Extract can fail after writing text, and Series has no independent status row.
    Only these steps convey information missing from the item summary.
    """
    start = health["resume_from"]
    if failed_stage == "extract" and start == "normalize":
        return "extract"
    if failed_stage == "classify_series" and start in ("index", None):
        return "classify_series"
    return start


def resume_options(start: Stage, allowed: dict[str, bool]) -> dict[str, bool]:
    remaining = STAGES[STAGES.index(start):]
    return {name: name in remaining and allowed.get(name, True) for name in STAGES}


def _add_outcome(row: dict[str, Any]) -> Literal["remaining", "failed", "skipped"]:
    status = row.get("status")
    if status in _FAILURES:
        return "failed"
    if status == "ignored" or (
        status == "skipped" and row.get("reason") not in {"already_ingested", "duplicate_content_sha256"}
    ):
        return "skipped"
    return "remaining"


def added_item_ids(rows: list[dict[str, Any]] | None) -> list[str]:
    return list(dict.fromkeys(row["item_id"] for row in rows or [] if row.get("item_id") and _add_outcome(row) == "remaining"))


def _message(row: dict[str, Any]) -> str:
    return str(row.get("error") or row.get("error_text") or row.get("reason") or row.get("status") or "failed")


def step_outcome(name: str, rows: list[dict[str, Any]], item_id: str | None) -> tuple[str, str | None]:
    if item_id:
        # Normalize may have collected results for earlier provider batches first.
        matching = [row for row in rows if row.get("item_id") == item_id]
        rows = matching[-1:] or [row for row in rows if not row.get("item_id") and not row.get("batch_id")]
        if not rows:
            return "failed", f"{name} returned no result for {item_id}"

    errors = []
    for row in rows:
        status, reason = row.get("status"), str(row.get("reason") or "")
        if name == "add":
            failed = _add_outcome(row) == "failed"
        elif status == "skipped":
            if reason in _STOP_REASONS:
                return "skipped", None
            failed = reason in _MISSING or reason.startswith("unsupported_extract_source_type") or name == "retry_download"
        else:
            failed = status in _FAILURES
        if failed:
            source = row.get("item_id") or row.get("source_url")
            errors.append(f"{source}: {_message(row)}" if source else _message(row))
    return ("failed", "\n".join(errors)) if errors else ("succeeded", None)


def job_progress(job: dict[str, Any]) -> dict[str, Any]:
    """Summarize the latest step per item. No database reads or source resolution."""
    items: dict[str, dict[str, Any]] = {}
    stages = enabled_stages(job["options"])
    last_stage = stages[-1] if stages else "retry_download"
    active = None
    for step in job["steps"]:
        stage = step["name"]
        if stage == "add":
            for row in step.get("result") or []:
                key = row.get("item_id")
                status = _add_outcome(row)
                if not key and status != "failed":
                    continue
                entry_key = key or f"source:{len(items)}"
                items[entry_key] = {
                    "key": entry_key, "label": row.get("title") or key or row.get("source_url") or "Source",
                    "stage": stage, "status": status,
                    "error": _message(row) if status == "failed" else None,
                    "resume_id": key if row.get("status") in {"failed", "unavailable"} else None,
                }
        item_id = step.get("item_id")
        if item_id:
            status = step["status"]
            if status == "succeeded":
                status = "completed" if stage == last_stage else "remaining"
            elif status == "running":
                status = "remaining"
            items[item_id] = {
                "key": item_id, "label": items.get(item_id, {}).get("label") or item_id,
                "stage": stage, "status": status, "error": step.get("error"),
                "resume_id": item_id if status == "failed" else None,
            }
        if step["status"] == "running" and job["status"] == "running":
            active = {"stage": stage, "label": items[item_id]["label"] if item_id else None}

    # A queued resume can finish before it needs a processing step.
    for result in job.get("results", []):
        key = result.get("item_id")
        if key and key not in items and result["status"] in {"skipped", "failed"}:
            items[key] = {
                "key": key, "label": key, "stage": "resume", "status": result["status"],
                "error": result.get("error"), "resume_id": None,
            }

    counts = dict.fromkeys(("completed", "failed", "skipped", "remaining"), 0)
    for item in items.values():
        counts[item["status"]] += 1
    return {"items": list(items.values()), "counts": counts, "active": active}
