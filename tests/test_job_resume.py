from pathlib import Path
from unittest.mock import Mock

import pytest

from personal_kb.app import KnowledgeBaseApp
from personal_kb.bilibili import BilibiliApiResult
from personal_kb.server_jobs import AddJobManager


@pytest.fixture
def video(tmp_path, monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    kb = KnowledgeBaseApp(tmp_path)
    payload = {
        "bvid": "BV1abcDEF123",
        "title": "video",
        "is_upower_exclusive": True,
        "is_upower_play": False,
        "pages": [
            {"page": n, "cid": 450 + n, "part": f"part{n}", "duration": 1800}
            for n in (1, 2)
        ],
    }
    kb.bilibili._fetch_api_result = Mock(return_value=BilibiliApiResult(0, None, payload))
    kb.bilibili._bbdown_binary = Mock(return_value="bbdown")
    info = """视频标题: video
发布时间: 2026-04-01 10:00:00 +0800
P1: [451] [part1] [00:30:00]
P2: [452] [part2] [00:30:00]"""
    monkeypatch.setattr("personal_kb.bilibili.run_command", Mock(return_value=Mock(stdout=info)))

    def download(args):
        directory = Path(args[args.index("--work-dir") + 1])
        (directory / "video.mp4").write_bytes(b"video")

    downloader = Mock(side_effect=download)
    kb.bilibili._run_bbdown_with_multithread_fallback = downloader
    kb.extract = Mock(side_effect=lambda item: [{"item_id": item, "status": "transcribed"}])
    kb.normalize = Mock(side_effect=lambda item: [{"item_id": item, "status": "normalized"}])
    try:
        first, second = kb.add("https://www.bilibili.com/video/BV1abcDEF123")
        kb.db.set_normalize_mode([second["item_id"]], "insights")
        payload["is_upower_play"] = True
        yield kb, first["item_id"], second["item_id"], downloader
    finally:
        kb.db.close()


def resume(kb, item_id, *, extract=True):
    return AddJobManager(kb).create_resume(
        item_ids=[item_id], extract=extract, normalize=True, classify_series=False, index=False
    )


@pytest.mark.parametrize("status", ["failed", "ignored", "unavailable"])
def test_resume_recovers_only_missing_part_under_original_id(video, status):
    kb, first, second, downloader = video
    kb.db.set_item_status(second, status, "2026-04-01")
    sibling = kb.db.get_item(first)
    job = resume(kb, second)
    assert [step["name"] for step in job["steps"]] == ["retry_download", "extract", "normalize"]
    assert job["status"] == "succeeded"
    downloader.assert_called_once()
    args = downloader.call_args.args[0]
    assert args[args.index("-p") + 1] == "2"
    assert kb.db.get_item(first) == sibling
    assert not kb.db.get_assets(first)
    assert kb.db.get_item(second)["normalize_mode"] == "insights"
    assert (kb.root / kb.db.get_assets(second, "raw_video")[0]["rel_path"]).read_bytes() == b"video"
    kb.extract.assert_called_once_with(second)
    kb.normalize.assert_called_once_with(second)


@pytest.mark.parametrize("raw_type", ["raw_video", "raw_audio"])
def test_resume_reuses_existing_media_but_recovers_deleted_files(video, raw_type):
    kb, _, second, downloader = video
    kb.db.set_item_status(second, "failed", "2026-04-01")
    raw = kb.root / "asset"
    raw.write_bytes(b"media")
    kb.bilibili.media.register_asset(second, raw_type, raw, {})
    assert resume(kb, second)["status"] == "succeeded"
    downloader.assert_not_called()
    raw.unlink()
    assert resume(kb, second, extract=False)["status"] == "succeeded"
    downloader.assert_not_called()
    assert resume(kb, second)["status"] == "succeeded"
    downloader.assert_called_once()


@pytest.mark.parametrize("code, reason", [(-403, "permission"), (-404, "not_found")])
def test_retry_reports_inaccessible_source_without_starting_extract(video, code, reason):
    kb, first, second, downloader = video
    kb.bilibili._fetch_api_result.return_value = BilibiliApiResult(code, "denied", None)
    job = resume(kb, second)
    assert job["status"] == "completed_with_errors"
    assert reason in job["errors"][0]["error"]
    assert job["errors"][0]["step"] == "retry_download"
    downloader.assert_not_called()
    kb.extract.assert_not_called()
    assert kb.db.get_item(second)["status"] == "ignored"
    assert {row["item_id"] for row in kb.db.list_items()} == {first, second}


def test_retry_rejects_changed_part_identity(video):
    kb, _, second, downloader = video
    item = kb.db.get_item(second)
    item["source_native"]["cid"] = "999"
    kb.db.upsert_item(item)
    job = resume(kb, second)
    assert job["status"] == "completed_with_errors"
    assert "P2" in job["errors"][0]["error"]
    downloader.assert_not_called()
    kb.extract.assert_not_called()


def test_retry_reports_bbdown_login_error_without_creating_another_item(video):
    kb, first, second, downloader = video
    kb.bilibili.inspect = Mock(side_effect=RuntimeError("Arg_KeyNotFound"))
    job = resume(kb, second)
    assert job["status"] == "completed_with_errors"
    assert "BBDown login" in job["errors"][0]["error"]
    assert {row["item_id"] for row in kb.db.list_items()} == {first, second}
    downloader.assert_not_called()
    kb.extract.assert_not_called()


@pytest.mark.parametrize("source,key,url", [
    ("youtube_video", "youtube:item:abc", "https://www.youtube.com/watch?v=abc"),
    ("xiaohongshu_live_replay", "xiaohongshu:replay:abc", "https://www.xiaohongshu.com/a/live_replay/abc"),
])
def test_failed_remote_video_retries_only_original_source(video, source, key, url):
    kb, _, second, _ = video
    item = kb.db.get_item(second)
    item.update(item_id="remote", canonical_key=key, source_type=source, source_url=url, status="failed")
    kb.db.upsert_item(item)
    kb.youtube.inspect = Mock(return_value=Mock(video_id="abc"))
    kb.xiaohongshu.inspect = Mock(return_value=Mock(replay_id="abc"))
    kb.youtube._ensure_video_downloaded = Mock(side_effect=RuntimeError("connection lost"))
    kb.xiaohongshu._ensure_replay_downloaded = Mock(side_effect=RuntimeError("connection lost"))
    job = resume(kb, "remote")
    assert job["status"] == "completed_with_errors"
    assert job["errors"][0]["step"] == "retry_download"
    assert "connection lost" in job["errors"][0]["error"]
    kb.extract.assert_not_called()
