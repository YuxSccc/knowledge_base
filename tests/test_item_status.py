from __future__ import annotations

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

    assert health == {"status": "ok", "label": "Ready", "reason": "", "can_resume": False}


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
