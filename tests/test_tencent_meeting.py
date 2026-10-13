from __future__ import annotations

from pathlib import Path

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.storage import item_paths, write_json
from personal_kb.tencent_meeting import TencentMeetingRecordingIngestor
from personal_kb.utils import utc_now_iso


def test_tencent_meeting_recovers_completed_download_after_asset_registration_failure(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    data_target = tmp_path / "large-disk" / "data"
    data_target.mkdir(parents=True)
    (root / "data").symlink_to(data_target, target_is_directory=True)
    paths = AppPaths.from_root(root)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        ingestor = TencentMeetingRecordingIngestor(root, paths, Settings.from_mapping(root, {}), db)
        inspection = ingestor.inspect(
            "curl --url 'https://example.cos.meeting.tencent.com/path/"
            "TM-20260920191852-952784222-recording-1_screen.mp4?token=secret'"
        )
        item_id = "item_recover_meeting"
        now = utc_now_iso()
        db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "tencent_meeting_recording",
                "canonical_key": inspection.canonical_key,
                "source_url": inspection.source_url,
                "title": inspection.title,
                "creator_id": None,
                "source_published_at": inspection.published_at_iso,
                "source_published_at_raw": inspection.published_at_raw,
                "source_timezone": inspection.source_timezone,
                "ingested_at": now,
                "group_key": inspection.meeting_key,
                "group_title": inspection.title,
                "sequence_no": inspection.sequence_no,
                "variant_label": inspection.variant_label,
                "source_native": inspection.source_native,
                "status": "failed",
                "updated_at": now,
            }
        )
        raw_paths = item_paths(paths, item_id)
        raw_paths.ensure()
        video_path = raw_paths.raw_dir / "video.mp4"
        video_path.write_bytes(b"complete-video")
        metadata_path = raw_paths.raw_dir / "source_metadata.json"
        write_json(metadata_path, {"source_url": inspection.source_url})

        resumed_path = ingestor._ensure_downloaded(db.get_item(item_id) or {}, inspection)
        assets = db.get_assets(item_id)
        refreshed = db.get_item(item_id)
    finally:
        db.close()

    assert resumed_path == video_path
    assert refreshed is not None
    assert refreshed["status"] == "downloaded"
    assert {asset["asset_type"] for asset in assets} == {"raw_metadata", "raw_video"}
    raw_video = next(asset for asset in assets if asset["asset_type"] == "raw_video")
    assert raw_video["rel_path"] == "data/items/item_recover_meeting/raw/video.mp4"
