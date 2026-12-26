"""Resume from current metadata even when an old page or job asks for a retry."""

from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from personal_kb.app import KnowledgeBaseApp
from personal_kb.server import create_app
from personal_kb.server_jobs import AddJobManager
from personal_kb.storage import item_paths


def success(item_id):
    return [{"item_id": item_id, "status": "succeeded"}]


@pytest.fixture
def doc(tmp_path, monkeypatch):
    kb = KnowledgeBaseApp(tmp_path)
    file = tmp_path / "report.txt"
    file.write_text("A sample report", encoding="utf-8")
    item_id = kb.add(str(file))[0]["item_id"]
    for name in ("extract", "normalize", "classify_series", "index"):
        monkeypatch.setattr(kb, name, Mock(side_effect=success))
    try:
        yield kb, item_id
    finally:
        kb.db.close()


def note(kb, item_id, *, ready=False):
    kb.db.upsert_normalized_note({
        "note_id": "note_" + item_id, "item_id": item_id, "provider": "test", "model_name": "test",
        "status": "succeeded", "note_json": {}, "generated_at": "today", "updated_at": "today", "error_text": None,
    })
    if ready:
        kb.db.upsert_item_index_status({
            "item_id": item_id, "status": "succeeded", "note_updated_at": "today", "updated_at": "today",
        })


@pytest.fixture
def manager(doc, monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    return AddJobManager(doc[0])


def names(job):
    return [row["name"] for row in job["steps"]]


def test_automatic_resume_matches_library_and_reuses_text(doc, manager):
    kb, item = doc
    job = manager.resume_item(item)
    assert names(job) == ["normalize", "classify_series", "index"]
    assert job["resume_from"] == "normalize"
    kb.extract.assert_not_called()


def test_only_revisit_extract_when_the_normalize_input_is_missing(doc, manager):
    kb, item = doc
    directory = item_paths(kb.paths, item).extracted_dir
    for path in directory.glob("source_text.*"):
        path.unlink()
    assert names(manager.resume_item(item)) == ["extract", "normalize", "classify_series", "index"]


def test_current_note_needs_only_index_even_without_media(doc, manager):
    kb, item = doc
    note(kb, item)
    kb.extractor.raw_media_paths = Mock(side_effect=AssertionError("unnecessary source probe"))
    assert names(manager.resume_item(item)) == ["index"]
    kb.normalize.assert_not_called()
    note(kb, item, ready=True)
    with pytest.raises(ValueError, match="complete"):
        manager.resume_item(item)
    assert len(manager.list()) == 1


def test_retry_failed_series_retains_disabled_stages_and_cannot_target_another_item(doc, manager):
    kb, item = doc
    note(kb, item)
    kb.classify_series.side_effect = RuntimeError("classification unavailable")
    previous = manager.create_resume(item_ids=[item], extract=False, normalize=False, classify_series=True, index=False)
    assert previous["status"] == "completed_with_errors"
    kb.classify_series.side_effect = success
    retry = manager.resume_item(item, retry_job_id=previous["job_id"])
    assert names(retry) == ["classify_series"]
    assert retry["progress"]["counts"]["completed"] == 1
    with pytest.raises(ValueError, match="retry"):
        manager.resume_item(item, retry_job_id=retry["job_id"])
    with pytest.raises(ValueError, match="retry"):
        manager.resume_item("other", retry_job_id=previous["job_id"])
    kb.normalize.assert_not_called()
    kb.index.assert_not_called()


def test_retry_of_extract_failure_does_not_assume_old_text_is_complete(doc, manager):
    kb, item = doc
    kb.extract.side_effect = RuntimeError("OCR failed after transcription")
    original = manager.create_resume(item_ids=[item], extract=True, normalize=True, classify_series=False, index=False)
    kb.extract.side_effect = success
    assert names(manager.resume_item(item, retry_job_id=original["job_id"])) == ["extract", "normalize"]


def test_queue_rechecks_stage_and_deduplicates_automatic_clicks(doc, monkeypatch):
    kb, item = doc
    manager = AddJobManager(kb)
    monkeypatch.setattr("threading.Thread.start", lambda thread: None)
    queued = manager.resume_item(item)
    assert manager.resume_item(item)["job_id"] == queued["job_id"]
    note(kb, item)
    manager._run(queued["job_id"])
    assert names(manager.get(queued["job_id"])) == ["index"]
    kb.normalize.assert_not_called()


def test_auto_resume_does_no_work_when_another_job_finishes_while_queued(doc, monkeypatch):
    kb, item = doc
    manager = AddJobManager(kb)
    monkeypatch.setattr("threading.Thread.start", lambda thread: None)
    queued = manager.resume_item(item)
    note(kb, item, ready=True)
    manager._run(queued["job_id"])
    finished = manager.get(queued["job_id"])
    assert finished["results"][0]["reason"] == "already_complete"
    assert finished["steps"] == []
    assert finished["progress"]["counts"]["skipped"] == 1


def test_http_resume_accepts_automatic_and_legacy_explicit_requests(doc, monkeypatch):
    kb, item = doc
    monkeypatch.setattr("personal_kb.server.KnowledgeBaseApp", lambda root: kb)
    # Queue without executing any background workers or starting a real service.
    monkeypatch.setattr(AddJobManager, "_run", lambda manager, job_id: None)
    client = TestClient(create_app(kb.root))
    url = f"/api/items/{item}/resume"
    assert client.post(url, json={"retry_job_id": "expired"}).status_code == 404
    assert client.post(url, json={"retry_job_id": "expired", "index": True}).status_code == 422
    assert client.post(url, json={"normalize_typo": False}).status_code == 422
    assert client.post("/api/items/not-present/resume", json={}).status_code == 404
    explicit = client.post(url, json={"normalize": False, "index": False})
    assert explicit.status_code == 200
    assert explicit.json()["options"] == {"extract": True, "normalize": False, "classify_series": True, "index": False}
    automatic = client.post(url, json={})
    assert automatic.status_code == 200
    assert automatic.json()["resume_from"] == "normalize"
    assert client.post(url).json()["job_id"] == automatic.json()["job_id"]


@pytest.mark.parametrize(("content", "expected"), [
    ('{"schema_version": 3, "topic_cards": []}', "normalize"),
    ('{"schema_version": 1}', "extract"),
    ('{', "extract"),
])
def test_only_reusable_note_files_can_replace_missing_input(doc, manager, content, expected):
    kb, item = doc
    paths = item_paths(kb.paths, item)
    for path in paths.extracted_dir.glob("source_text.*"):
        path.unlink()
    (paths.normalized_dir / "structured_note.json").write_text(content, encoding="utf-8")
    assert names(manager.resume_item(item))[0] == expected


def test_resume_can_render_an_existing_video_transcript_without_raw_media(doc, manager):
    kb, item = doc
    record = dict(kb.db.get_item(item), item_id="item_video", canonical_key="youtube:sample",
                  source_type="youtube_video", status="transcribed")
    kb.db.upsert_item(record)
    item = record["item_id"]
    paths = item_paths(kb.paths, item)
    paths.ensure()
    transcript = paths.extracted_dir / "transcript.json"
    transcript.write_text('{"model":"test","segments":[{"start":0,"text":"Stored"}]}', encoding="utf-8")
    assert names(manager.resume_item(item)) == ["normalize", "classify_series", "index"]
    kb._ensure_export_assets(record)
    assert "Stored" in (paths.extracted_dir / "transcript.md").read_text(encoding="utf-8")


def test_pending_retry_cannot_silently_replace_a_different_resume_request(doc, manager, monkeypatch):
    kb, item = doc
    kb.normalize.side_effect = RuntimeError("timeout")
    job = manager.create_resume(item_ids=[item], extract=False, normalize=True, classify_series=False, index=False)
    monkeypatch.setattr("threading.Thread.start", lambda thread: None)
    pending = manager.resume_item(item, retry_job_id=job["job_id"])
    assert manager.resume_item(item, retry_job_id=job["job_id"])["job_id"] == pending["job_id"]
    with pytest.raises(ValueError, match="already"):
        manager.resume_item(item)


def test_resume_finishes_pending_extraction_before_selecting_the_next_stage(doc, manager):
    kb, item = doc
    note(kb, item)
    paths = item_paths(kb.paths, item)
    # Extract saved a complete revision but has not made it current yet.
    with kb.extractor._stage_extraction(item, paths.extracted_dir, force=True) as stage:
        (stage.path / "source_text.txt").write_text("Updated report", encoding="utf-8")

    job = manager.resume_item(item)
    assert names(job) == ["normalize", "classify_series", "index"]
    assert (paths.extracted_dir / "source_text.txt").read_text(encoding="utf-8") == "Updated report"
    assert kb.db.get_normalized_note(item) is None
    assert not (paths.item_dir / ".extract-publish").exists()
    kb.extract.assert_not_called()


@pytest.mark.parametrize(("source", "hint"), [
    ("local_video", "original video"),
    ("tencent_meeting_recording", "fresh Tencent Meeting"),
    ("text_document", "original document"),
])
def test_missing_original_tells_the_user_what_to_supply(doc, manager, source, hint):
    kb, original = doc
    item = "item_missing"
    kb.db.upsert_item(dict(kb.db.get_item(original), item_id=item, canonical_key="missing",
                           source_type=source, status="failed"))
    kb.extract = KnowledgeBaseApp.extract.__get__(kb)
    job = manager.resume_item(item)
    assert job["status"] == "completed_with_errors"
    assert hint in job["progress"]["items"][0]["error"]
    kb.normalize.assert_not_called()
