from __future__ import annotations

import pytest

from personal_kb.item_status import item_health


def test_item_health_ready_note_is_not_resumable() -> None:
    health = item_health(
        {"status": "downloaded"},
        {"status": "succeeded", "updated_at": "2026-05-01T00:00:00+00:00"},
        {
            "status": "succeeded",
            "note_updated_at": "2026-05-01T00:00:00+00:00",
        },
    )

    assert health == {"status": "ok", "label": "Ready", "reason": "", "can_resume": False, "resume_from": None}


def test_item_health_succeeded_note_without_index_needs_index() -> None:
    health = item_health({"status": "extracted"}, {"status": "succeeded", "updated_at": "2026-05-01T00:00:00+00:00"})

    assert health["status"] == "warn"
    assert health["label"] == "Needs index"
    assert "not been indexed" in health["reason"]
    assert health["can_resume"] is True


def test_item_health_succeeded_note_with_failed_index_is_resumable() -> None:
    health = item_health(
        {"status": "extracted"},
        {"status": "succeeded", "updated_at": "2026-05-01T00:00:00+00:00"},
        {
            "status": "failed",
            "error_text": "index unavailable",
            "note_updated_at": "2026-05-01T00:00:00+00:00",
        },
    )

    assert health["status"] == "error"
    assert health["label"] == "Index failed"
    assert health["reason"] == "index unavailable"
    assert health["can_resume"] is True


def test_item_health_succeeded_note_with_stale_index_needs_index() -> None:
    health = item_health(
        {"status": "extracted"},
        {"status": "succeeded", "updated_at": "2026-05-02T00:00:00+00:00"},
        {
            "status": "succeeded",
            "note_updated_at": "2026-05-01T00:00:00+00:00",
        },
    )

    assert health["status"] == "warn"
    assert health["label"] == "Needs index"
    assert "newer" in health["reason"]
    assert health["can_resume"] is True


def test_item_health_normalize_failed_is_persistently_visible() -> None:
    health = item_health({"status": "extracted"}, {"status": "failed", "error_text": "timeout"})

    assert health["status"] == "error"
    assert health["label"] == "Normalize failed"
    assert health["reason"] == "timeout"
    assert health["can_resume"] is True


def test_item_health_downloaded_item_needs_extract() -> None:
    health = item_health({"status": "downloaded"}, None)

    assert health["status"] == "warn"
    assert health["label"] == "Needs extract"
    assert health["can_resume"] is True


def test_item_health_unavailable_source_keeps_permission_reason() -> None:
    health = item_health({"status": "unavailable"}, None)

    assert health["status"] == "error"
    assert health["label"] == "Source unavailable"
    assert "permission" in health["reason"]
    assert health["can_resume"] is True


@pytest.mark.parametrize(("source", "note", "index", "expected"), [
    ("transcribed", None, None, "normalize"),
    ("extracted", None, None, "normalize"),
    ("extracted", "failed", None, "normalize"),
    ("transcribed", "submitted", None, "normalize"),
    ("downloaded", "failed", None, "extract"),
    ("pending", None, None, "extract"),
    ("failed", "failed", None, "extract"),
    ("ignored", None, None, "extract"),
    ("unavailable", None, None, "extract"),
    ("transcribed", "succeeded", None, "index"),
    ("transcribed", "succeeded", "failed", "index"),
    ("transcribed", "succeeded", "succeeded", None),
])
def test_health_and_resume_use_the_same_stage(source, note, index, expected):
    state = item_health({"status": source}, {"status": note}, {"status": index})
    assert state["resume_from"] == expected
    assert state["can_resume"] == (expected is not None)


def test_database_revision_and_backend_must_match_before_resuming_is_disabled():
    item = {"status": "extracted"}
    note = {"status": "succeeded", "updated_at": "now"}
    for backend, updated in (("sqlite", "before"), ("elasticsearch", "now")):
        record = {"status": "succeeded", "backend": backend, "note_updated_at": updated}
        assert item_health(item, note, record)["resume_from"] == "index"
