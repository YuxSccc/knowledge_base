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


@pytest.mark.parametrize("cancel_at", ["add", "extract", "normalize", "classify_series", "index"])
def test_cancel_running_collection_stops_before_next_item_or_stage(pipeline, cancel_at):
    manager, kb = pipeline
    calls = []

    def action(stage, item):
        calls.append((stage, item))
        if stage == cancel_at:
            manager.cancel(manager.list()[0]["job_id"])
        if stage == "add":
            return [{"item_id": "a"}, {"item_id": "b"}]
        return [{"item_id": item, "status": "succeeded"}]

    stages = ["extract", "normalize", "classify_series", "index"]
    for name in ["add", *stages]:
        getattr(kb, name).side_effect = lambda item, stage=name: action(stage, item)
    job = add_job(manager)
    expected = [("add", "collection"), *((name, item) for name in stages for item in ("a", "b"))]
    stop = next(i for i, (stage, _) in enumerate(expected) if stage == cancel_at)
    assert calls == expected[:stop + 1]
    assert job["status"] == "canceled"
    assert job["results"][0]["status"] == "canceled"
    assert len(job["steps"]) == len(calls)
    assert all(step["status"] == "succeeded" for step in job["steps"])
    assert job["errors"] == []


def test_cancel_during_resume_download_stops_extract_and_following_targets(pipeline):
    manager, kb = pipeline
    kb.db.get_item.return_value = {"item_id": "first", "source_type": "bilibili_video", "source_url": "url"}
    kb.extractor.raw_media_paths.return_value = (None, None)
    kb.bilibili.retry_download.side_effect = lambda item: manager.cancel(manager.list()[0]["job_id"])
    job = manager.create_resume(item_ids=["first", "second"], extract=True, normalize=True, classify_series=True, index=True)
    assert job["status"] == "canceled"
    assert [step["name"] for step in job["steps"]] == ["retry_download"]
    assert [result["target"] for result in job["results"]] == ["first"]
    kb.extract.assert_not_called()
    kb.normalize.assert_not_called()


def test_cancel_between_queue_and_pending_cannot_be_overwritten(pipeline, monkeypatch):
    manager, kb = pipeline
    mark = manager._mark

    def cancel_before_mark(job_id, **kwargs):
        if kwargs["status"] == "pending":
            manager.cancel(job_id)
        return mark(job_id, **kwargs)

    monkeypatch.setattr(manager, "_mark", cancel_before_mark)
    job = add_job(manager)
    assert job["status"] == "canceled"
    assert job["finished_at"]
    kb.add.assert_not_called()


def test_job_progress_uses_the_same_outcomes_as_the_worker(pipeline):
    manager, kb = pipeline
    kb.add.return_value = [
        {"item_id": "done", "title": "Duplicate", "status": "skipped", "reason": "already_ingested"},
        {"item_id": "ignored", "status": "skipped", "reason": "marked_unavailable"},
        {"item_id": "failed", "status": "failed", "error": "download interrupted"},
        {"status": "failed", "error": "no item"},
        {"item_id": "problem", "status": "downloaded"},
    ]
    kb.normalize.side_effect = lambda item: [
        {"item_id": item, "status": "failed", "error": "quota"} if item == "problem"
        else {"item_id": item, "status": "normalized"}
    ]
    job = manager.create(targets=["collection"], metadata_by_target={}, normalize=True, classify_series=False, index=False)
    progress = job["progress"]
    assert progress == manager.list()[0]["progress"]
    assert progress["counts"] == {"completed": 1, "failed": 3, "skipped": 1, "remaining": 0}
    assert progress["active"] is None
    rows = {row["key"]: row for row in progress["items"]}
    assert rows["done"]["status"] == "completed"
    assert rows["done"]["label"] == "Duplicate"
    assert rows["ignored"]["status"] == "skipped"
    assert rows["problem"]["stage"] == "normalize"
    assert rows["problem"]["error"] == "problem: quota"
    assert {row["resume_id"] for row in rows.values() if row.get("resume_id")} == {"failed", "problem"}
    assert kb.extract.call_args_list == [call("done"), call("problem")]
    kb.index.assert_not_called()


def test_progress_describes_running_step_without_exposing_mutable_state(pipeline):
    manager, kb = pipeline
    kb.add.return_value = [{"item_id": "a", "title": "First"}, {"item_id": "b", "title": "Second"}]
    snapshots = []

    def extract(item):
        snapshots.append(manager.list()[0])
        return [{"item_id": item, "status": "extracted"}]

    kb.extract.side_effect = extract
    job = add_job(manager)
    assert snapshots[0]["progress"]["active"] == {"stage": "extract", "label": "First"}
    assert snapshots[1]["progress"]["active"] == {"stage": "extract", "label": "Second"}
    assert snapshots[1]["progress"]["counts"]["remaining"] == 2
    assert job["progress"]["counts"]["completed"] == 2


@pytest.mark.parametrize(("stage", "reason"), [("extract", "item_deleted"), ("classify_series", "normalized_note_changed")])
def test_superseded_work_never_reaches_the_next_stage(pipeline, stage, reason):
    manager, kb = pipeline
    kb.add.return_value = [{"item_id": "a"}]
    getattr(kb, stage).side_effect = lambda item: [{"item_id": item, "status": "skipped", "reason": reason}]
    job = add_job(manager)
    kb.index.assert_not_called()
    assert job["steps"][-1]["status"] == "skipped"
    assert job["progress"]["counts"]["skipped"] == 1
    assert job["errors"] == []


def test_unavailable_is_not_reported_as_a_successful_download(pipeline):
    manager, kb = pipeline
    kb.add.return_value = [{"item_id": "offline", "status": "unavailable", "reason": "login required"}]
    job = add_job(manager)
    assert job["status"] == "completed_with_errors"
    assert job["progress"]["items"][0]["resume_id"] == "offline"
    kb.extract.assert_not_called()
