from unittest.mock import Mock, call

import pytest

from personal_kb.server_jobs import AddJobManager


@pytest.fixture
def pipeline(monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    kb = Mock()
    kb.extract.side_effect = lambda item: [{"item_id": item, "status": "extracted"}]
    kb.normalize.side_effect = lambda item: [{"item_id": item, "status": "skipped", "reason": "already_normalized_v3"}]
    kb.classify_series.side_effect = lambda item: [{"item_id": item, "status": "unchanged"}]
    kb.index.side_effect = lambda item: [{"item_id": item, "status": "skipped", "reason": "already_indexed"}]
    return AddJobManager(kb), kb


def add_job(manager):
    return manager.create(targets=["collection"], metadata_by_target={}, normalize=True, classify_series=True, index=True)


def test_collection_remembers_insights_for_unavailable_items_without_running_them(pipeline):
    manager, kb = pipeline
    kb.add.return_value = [
        {"item_id": "offline", "status": "skipped", "reason": "marked_unavailable"},
        {"item_id": "ready", "status": "transcribed"},
    ]
    manager.create(targets=["collection"], metadata_by_target={}, normalize_mode="insights",
                   normalize=True, classify_series=True, index=True)
    kb.db.set_normalize_mode.assert_called_once_with(["offline", "ready"], "insights")
    kb.normalize.assert_called_once_with("ready")


def test_mixed_add_and_normalize_failures_do_not_stop_healthy_siblings(pipeline):
    manager, kb = pipeline
    kb.add.return_value = [
        {"item_id": "bad_download", "status": "failed", "error": "download interrupted"},
        {"item_id": "unavailable", "status": "skipped", "reason": "marked_unavailable"},
        {"item_id": "bad_note", "status": "transcribed"},
        {"item_id": "good", "status": "skipped", "reason": "already_ingested"},
    ]
    def normalize(item):
        if item == "bad_note":
            return [{"item_id": item, "status": "failed", "error": "quota exhausted"}]
        return [{"item_id": "other", "status": "failed", "error": "old batch"}, {"item_id": item, "status": "normalized"}]
    kb.normalize.side_effect = normalize
    job = add_job(manager)

    assert job["status"] == "completed_with_errors"
    assert kb.extract.call_args_list == [call("bad_note"), call("good")]
    kb.classify_series.assert_called_once_with("good")
    kb.index.assert_called_once_with("good")
    assert job["results"][0]["status"] == "failed"
    assert {step["name"] for step in job["steps"] if step["status"] == "failed"} == {"add", "normalize"}
    assert any("quota exhausted" in row["error"] for row in job["errors"])
    assert any("download interrupted" in row["error"] for row in job["errors"])


@pytest.mark.parametrize("exception", [False, True])
def test_resume_stops_failed_item_and_continues_other_items(pipeline, exception):
    manager, kb = pipeline
    kb.db.get_item.side_effect = lambda item: {"item_id": item, "status": "transcribed"}
    def extract(item):
        if item == "bad":
            if exception:
                raise ValueError("cannot extract")
            return [{"item_id": item, "status": "failed", "error_text": "cannot extract"}]
        return [{"item_id": item, "status": "extracted"}]
    kb.extract.side_effect = extract
    job = manager.create_resume(item_ids=["bad", "good"], extract=True, normalize=True, classify_series=True, index=True)
    assert job["status"] == "completed_with_errors"
    assert [r["status"] for r in job["results"]] == ["failed", "succeeded"]
    kb.normalize.assert_called_once_with("good")
    kb.index.assert_called_once_with("good")
    assert "cannot extract" in job["errors"][0]["error"]


def test_empty_or_ignored_add_never_expands_original_target(pipeline):
    manager, kb = pipeline
    kb.add.return_value = [{"item_id": "ignored", "status": "skipped", "reason": "bilibili_bbdown_unavailable"}]
    assert add_job(manager)["status"] == "succeeded"
    kb.extract.assert_not_called()
    kb.index.assert_not_called()
