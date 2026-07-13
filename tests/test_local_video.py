from __future__ import annotations

from pathlib import Path

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.local_video import LocalVideoIngestor, LocalVideoUserMeta


def test_local_video_add_copies_media_and_persists_user_metadata(tmp_path: Path, monkeypatch) -> None:
    video_path = tmp_path / "meeting-recording.mp4"
    video_path.write_bytes(b"not-a-real-video")
    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        ingestor = LocalVideoIngestor(tmp_path, paths, Settings.from_mapping(tmp_path, {}), db)
        monkeypatch.setattr(ingestor.media, "ensure_probe", lambda *args, **kwargs: Path("probe.json"))
        monkeypatch.setattr(ingestor.media, "ensure_transcript", lambda *args, **kwargs: None)

        result = ingestor.add(
            video_path,
            user_meta=LocalVideoUserMeta(
                title="宏观策略分享",
                title_mode="manual",
                creator_name="分析师 A",
                organization_name="研究团队",
                published_at_iso="2026-07-12T09:30:00+08:00",
                published_at_raw="web_upload:2026-07-12T09:30:00+08:00",
            ),
        )[0]
        item = db.get_item(str(result["item_id"]))
        assets = db.get_assets(str(result["item_id"]))
    finally:
        db.close()

    assert item is not None
    assert item["source_type"] == "local_video"
    assert item["title"] == "宏观策略分享"
    assert item["creator_name"] == "分析师 A"
    assert item["source_published_at"] == "2026-07-12T09:30:00+08:00"
    assert item["source_native"]["organization_name"] == "研究团队"
    assert item["source_native"]["title_mode"] == "manual"
    raw_video = next(asset for asset in assets if asset["asset_type"] == "raw_video")
    assert (tmp_path / raw_video["rel_path"]).read_bytes() == b"not-a-real-video"
