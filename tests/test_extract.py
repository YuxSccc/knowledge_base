from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.extract import ExtractionService
from personal_kb.ingest_common import register_file_asset
from personal_kb.storage import item_paths, stable_id, write_json


class ExtractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.paths = AppPaths.from_root(self.root)
        self.paths.ensure()
        self.settings = Settings(
            bbdown_path=None,
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
            asr_model="turbo",
            asr_device="cpu",
            asr_compute_type="float16",
            asr_beam_size=5,
            asr_vad_filter=True,
            sparse_timestamp_seconds=30,
            llm_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            llm_api_key="test-key",
            llm_model="qwen3.5-plus",
            llm_temperature=0.0,
            llm_timeout_seconds=30,
            llm_batch_completion_window="24h",
            llm_debug_prompt="",
            zsxq_access_token="",
            zsxq_user_agent="",
        )
        self.db = Database(self.paths.meta_db)
        self.service = ExtractionService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tempdir.cleanup()

    def _create_item(self, item_id: str, *, source_type: str) -> dict[str, object]:
        now = "2026-05-02T10:00:00+08:00"
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": source_type,
                "canonical_key": f"{source_type}:{item_id}",
                "source_url": f"https://example.com/{item_id}",
                "title": "测试条目",
                "creator_id": None,
                "source_published_at": now,
                "source_published_at_raw": now,
                "source_timezone": "+08:00",
                "ingested_at": now,
                "group_key": None,
                "group_title": None,
                "sequence_no": 1,
                "variant_label": None,
                "source_native": {"duration_seconds": 60},
                "status": "downloaded",
                "updated_at": now,
            }
        )
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        item = self.db.get_item(item_id)
        assert item is not None
        return item

    def _write_succeeded_note(self, item_id: str) -> None:
        paths = item_paths(self.paths, item_id)
        write_json(paths.normalized_dir / "structured_note.json", {"schema_version": 3, "topic_cards": []})
        self.db.upsert_normalized_note(
            {
                "note_id": stable_id("note", item_id),
                "item_id": item_id,
                "provider": "test",
                "model_name": "test",
                "status": "succeeded",
                "note_json": {"schema_version": 3, "topic_cards": []},
                "generated_at": "2026-05-02T10:00:00+08:00",
                "updated_at": "2026-05-02T10:00:00+08:00",
                "error_text": None,
            }
        )

    def test_extract_document_from_raw_document_rebuilds_source_text_and_clears_note(self) -> None:
        item = self._create_item("item_extract_doc", source_type="zsxq_talk")
        raw_path = item_paths(self.paths, "item_extract_doc").raw_dir / "source.txt"
        raw_path.write_text("第一段知识星球长文。\n第二段内容。", encoding="utf-8")
        register_file_asset(self.db, root=self.root, item_id="item_extract_doc", asset_type="raw_document", path=raw_path, metadata_json={"kind": "document"})
        self._write_succeeded_note("item_extract_doc")

        with patch.object(self.service.item_cleanup.indexer, "delete_items", return_value={"status": "deleted"}) as delete_mock:
            results = self.service.extract_items([item])

        self.assertEqual(results[0]["status"], "extracted")
        delete_mock.assert_called_once()
        paths = item_paths(self.paths, "item_extract_doc")
        self.assertTrue((paths.extracted_dir / "source_text.json").exists())
        self.assertIn("第一段知识星球长文", (paths.extracted_dir / "source_text.md").read_text(encoding="utf-8"))
        payload = json.loads((paths.extracted_dir / "source_text.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["source_type"], "zsxq_talk")
        self.assertIsNone(self.db.get_normalized_note("item_extract_doc"))

    def test_extract_bilibili_raw_audio_runs_transcript_without_visual_llm(self) -> None:
        item = self._create_item("item_extract_audio", source_type="bilibili_video")
        raw_path = item_paths(self.paths, "item_extract_audio").raw_dir / "audio.m4a"
        raw_path.write_bytes(b"fake-audio")
        register_file_asset(self.db, root=self.root, item_id="item_extract_audio", asset_type="raw_audio", path=raw_path, metadata_json={"kind": "audio"})
        self._write_succeeded_note("item_extract_audio")

        with (
            patch.object(self.service.bilibili.media, "ensure_probe") as probe_mock,
            patch.object(self.service.bilibili.media, "ensure_transcript") as transcript_mock,
            patch.object(self.service.visual, "ensure_ocr_artifacts") as visual_mock,
            patch.object(self.service.item_cleanup.indexer, "delete_items", return_value={"status": "deleted"}) as delete_mock,
        ):
            results = self.service.extract_items([item])

        self.assertEqual(results[0]["status"], "transcribed")
        self.assertEqual(results[0]["visual"]["status"], "skipped_no_raw_video")
        probe_mock.assert_called_once()
        transcript_mock.assert_called_once()
        visual_mock.assert_not_called()
        delete_mock.assert_called_once()
        self.assertIsNone(self.db.get_normalized_note("item_extract_audio"))

    def test_extract_invalidates_existing_es_docs_when_rebuilding_note(self) -> None:
        item = self._create_item("item_extract_stale_index", source_type="zsxq_talk")
        raw_path = item_paths(self.paths, "item_extract_stale_index").raw_dir / "source.txt"
        raw_path.write_text("需要重建的内容。", encoding="utf-8")
        register_file_asset(self.db, root=self.root, item_id="item_extract_stale_index", asset_type="raw_document", path=raw_path, metadata_json={"kind": "document"})
        self._write_succeeded_note("item_extract_stale_index")
        self.db.upsert_item_index_status(
            {
                "item_id": "item_extract_stale_index",
                "backend": "elasticsearch",
                "status": "succeeded",
                "indexed_at": "2026-05-02T10:00:00+08:00",
                "note_updated_at": "2026-05-02T10:00:00+08:00",
                "document_count": 1,
                "error_text": None,
                "updated_at": "2026-05-02T10:00:00+08:00",
            }
        )

        with patch.object(self.service.item_cleanup.indexer, "delete_items", return_value={"status": "deleted"}) as delete_mock:
            result = self.service.extract_item(item)

        self.assertEqual(result["status"], "extracted")
        delete_mock.assert_called_once()
        self.assertEqual(delete_mock.call_args.args[0][0]["item_id"], "item_extract_stale_index")
        self.assertIsNone(self.db.get_normalized_note("item_extract_stale_index"))

    def test_extract_bilibili_raw_video_runs_transcript_and_visual_ocr(self) -> None:
        item = self._create_item("item_extract_bili_video", source_type="bilibili_video")
        raw_path = item_paths(self.paths, "item_extract_bili_video").raw_dir / "video.mp4"
        raw_path.write_bytes(b"fake-video")
        register_file_asset(self.db, root=self.root, item_id="item_extract_bili_video", asset_type="raw_video", path=raw_path, metadata_json={"kind": "video"})

        with (
            patch.object(self.service.bilibili.media, "ensure_probe") as probe_mock,
            patch.object(self.service.bilibili.media, "ensure_transcript") as transcript_mock,
            patch.object(self.service.visual, "ensure_ocr_artifacts", return_value={"status": "ocr_ready", "cached": False}) as visual_mock,
        ):
            results = self.service.extract_items([item])

        self.assertEqual(results[0]["status"], "transcribed")
        self.assertEqual(results[0]["visual"]["status"], "ocr_ready")
        self.assertEqual(results[0]["raw_path"], str(raw_path))
        probe_mock.assert_called_once()
        self.assertEqual(probe_mock.call_args.kwargs["asset_type"], "media_probe")
        transcript_mock.assert_called_once()
        visual_mock.assert_called_once()

    def test_extract_video_raw_prepares_visual_ocr_artifacts(self) -> None:
        item = self._create_item("item_extract_video", source_type="tencent_meeting_recording")
        raw_path = item_paths(self.paths, "item_extract_video").raw_dir / "recording.mp4"
        raw_path.write_bytes(b"fake-video")
        register_file_asset(self.db, root=self.root, item_id="item_extract_video", asset_type="raw_video", path=raw_path, metadata_json={"kind": "video"})

        with (
            patch.object(self.service.tencent_meeting.media, "ensure_probe") as probe_mock,
            patch.object(self.service.tencent_meeting.media, "ensure_transcript") as transcript_mock,
            patch.object(self.service.visual, "ensure_ocr_artifacts", return_value={"status": "ocr_ready", "cached": False, "frame_count": 3}) as visual_mock,
        ):
            results = self.service.extract_items([item])

        self.assertEqual(results[0]["status"], "transcribed")
        self.assertEqual(results[0]["visual"]["status"], "ocr_ready")
        probe_mock.assert_called_once()
        transcript_mock.assert_called_once()
        visual_mock.assert_called_once()

    def test_extract_youtube_raw_video_runs_transcript_and_visual_ocr(self) -> None:
        item = self._create_item("item_extract_youtube", source_type="youtube_video")
        raw_path = item_paths(self.paths, "item_extract_youtube").raw_dir / "video.mp4"
        raw_path.write_bytes(b"fake-video")
        register_file_asset(self.db, root=self.root, item_id="item_extract_youtube", asset_type="raw_video", path=raw_path, metadata_json={"kind": "video"})

        with (
            patch.object(self.service.youtube.media, "ensure_probe") as probe_mock,
            patch.object(self.service.youtube.media, "ensure_transcript") as transcript_mock,
            patch.object(self.service.visual, "ensure_ocr_artifacts", return_value={"status": "ocr_ready", "cached": False}) as visual_mock,
        ):
            results = self.service.extract_items([item])

        self.assertEqual(results[0]["status"], "transcribed")
        self.assertEqual(results[0]["visual"]["status"], "ocr_ready")
        probe_mock.assert_called_once()
        transcript_mock.assert_called_once()
        visual_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
