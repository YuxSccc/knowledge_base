from pathlib import Path
from unittest.mock import Mock

import pytest

from personal_kb.app import KnowledgeBaseApp
from personal_kb.bilibili import PageInfo, VideoInspection

VIDEO = "https://www.bilibili.com/video/BV1abcDEF123"
SEASON = "https://space.bilibili.com/42/lists/456?type=season"


@pytest.mark.parametrize("target", [VIDEO, SEASON])
def test_reimport_completes_missing_parts_and_discovers_new_parts(tmp_path, monkeypatch, target):
    kb = KnowledgeBaseApp(tmp_path)
    bili = kb.bilibili
    parts = [PageInfo(i, str(100 + i), f"Part {i}", 600) for i in (1, 2, 3)]
    inspection = VideoInspection(VIDEO, "BV1abcDEF123", "123", "Course", "2026-05-01",
                                 "2026-05-01T00:00:00+08:00", "+08:00", None, None, None, None, parts, "")
    monkeypatch.setattr(bili, "list_collection_videos", lambda _: [VIDEO])
    monkeypatch.setattr(bili, "preflight_access", lambda _: None)
    monkeypatch.setattr(bili, "inspect", lambda _: inspection)
    monkeypatch.setattr(bili.media, "ensure_probe", Mock())
    attempts = []
    def download(item, inspection, page, source_native):
        attempts.append(page.page)
        if page.page == 2 and attempts.count(2) == 1:
            raise RuntimeError("interrupted download")
        return Path("local-test-video")
    monkeypatch.setattr(bili, "_ensure_video_downloaded", download)
    monkeypatch.setattr(bili.media, "ensure_transcript",
                        lambda item, path, **kwargs: kb.db.set_item_status(item["item_id"], "transcribed", "2026-05-02"))

    first = kb.add(target)
    assert [row["status"] for row in first] == ["transcribed", "failed", "transcribed"]
    assert first[1]["item_id"] == kb.db.get_item_by_key("bilibili:item:BV1abcDEF123:102")["item_id"]
    parts.append(PageInfo(4, "104", "Part 4", 600))
    retry = kb.add(target)
    assert [row["status"] for row in retry] == ["skipped", "transcribed", "skipped", "transcribed"]
    assert attempts == [1, 2, 3, 2, 4]


@pytest.mark.parametrize("path", ["42/lists/456?type=series", "42/lists/not-a-number", "42/lists", "42/channel/collectiondetail?sid=4"])
def test_unrecognized_collection_never_dispatches_to_creator(tmp_path, monkeypatch, path):
    kb = KnowledgeBaseApp(tmp_path)
    creator = Mock(side_effect=AssertionError("unexpected full creator import"))
    monkeypatch.setattr(kb.bilibili, "list_creator_videos", creator)
    with pytest.raises(ValueError, match="unsupported"):
        kb.add("https://space.bilibili.com/" + path)
    creator.assert_not_called()
