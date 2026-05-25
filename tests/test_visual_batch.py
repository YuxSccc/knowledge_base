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
from personal_kb.storage import item_paths, sha256_file, stable_id, write_json
from personal_kb.visual_extraction import VISUAL_RECOGNIZE_STAGE, VISUAL_SELECT_STAGE, VideoVisualExtractionService


class VisualBatchTests(unittest.TestCase):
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
            visual_target_prompt_tokens=100000,
            visual_max_select_per_full_budget=15,
        )
        self.db = Database(self.paths.meta_db)
        self.service = VideoVisualExtractionService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tempdir.cleanup()

    def _create_video_item(self) -> dict[str, object]:
        item_id = "item_visual_batch"
        now = "2026-04-30T10:00:00+08:00"
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "tencent_meeting_recording",
                "canonical_key": "tm:test",
                "source_url": "https://example.com/video",
                "title": "测试会议",
                "creator_id": None,
                "creator_name": "tester",
                "source_published_at": now,
                "source_published_at_raw": now,
                "source_timezone": "+08:00",
                "ingested_at": now,
                "group_key": None,
                "group_title": None,
                "sequence_no": 1,
                "variant_label": None,
                "source_native": {},
                "status": "extracted",
                "updated_at": now,
            }
        )
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        raw_video = paths.raw_dir / "recording.mp4"
        raw_video.write_bytes(b"fake-video")
        self.db.upsert_asset(
            {
                "asset_id": stable_id("asset", f"{item_id}:raw_video"),
                "item_id": item_id,
                "asset_type": "raw_video",
                "rel_path": str(raw_video.relative_to(self.root)),
                "sha256": sha256_file(raw_video),
                "size_bytes": raw_video.stat().st_size,
                "mime_type": "video/mp4",
                "metadata_json": {},
                "created_at": now,
            }
        )
        loaded = self.db.get_item(item_id)
        assert loaded is not None
        return loaded

    def test_visual_select_and_recognize_batch_artifacts_are_finalized(self) -> None:
        item = self._create_video_item()
        item_id = str(item["item_id"])
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        frame_path = visual_dir / "scene_frames" / "frame_0001.jpg"
        frame_path.parent.mkdir(parents=True, exist_ok=True)
        frame_path.write_bytes(b"fake-jpeg")
        rows = [
            {
                "index": 1,
                "timestamp": "00:00:10",
                "path": str(frame_path.relative_to(self.root)),
                "cleaned_text": "收入 10 亿元 利润 2 亿元",
                "cleaned_chars": 12,
                "numeric_token_count": 2,
                "table_like_line_count": 1,
                "info_score": 10,
                "table_like_lines": ["收入 10 亿元 利润 2 亿元"],
            }
        ]
        raw_video = self.root / str(self.db.get_assets(item_id, "raw_video")[0]["rel_path"])
        write_json(visual_dir / "scene_frames_manifest.json", {"source_sha256": sha256_file(raw_video), "frame_count": len(rows)})
        write_json(visual_dir / "ocr.json", {"summary": {}, "rows": rows})

        with patch.object(self.service, "_is_cache_current", return_value=False):
            select_state = self.service.batch_state(item)
        self.assertFalse(select_state["ready"])
        self.assertEqual(select_state["stage"], VISUAL_SELECT_STAGE)
        self.assertEqual(len(select_state["requests"]), 1)

        selected = {
            "selected": [
                {
                    "index": 1,
                    "timestamp": "00:00:10",
                    "path": "data/items/wrong/extracted/visual/scene_frames/candidate_9999.jpg",
                    "reason": "含财务表格",
                    "duplicate_group": "slide-1",
                    "confidence": "high",
                }
            ]
        }
        self.service.process_frame_selection_batch_output(
            request=select_state["requests"][0],
            response_body={"choices": [{"message": {"content": json.dumps(selected, ensure_ascii=False)}}], "usage": {"total_tokens": 20}},
        )
        self.assertTrue(self.service.finalize_frame_selection_if_ready(item_id))
        selection_payload = json.loads((visual_dir / "frame_selection.json").read_text(encoding="utf-8"))
        self.assertEqual(selection_payload["selected"][0]["path"], str(frame_path.relative_to(self.root)))

        with patch.object(self.service, "_is_cache_current", return_value=False):
            recognize_state = self.service.batch_state(item)
        self.assertFalse(recognize_state["ready"])
        self.assertEqual(recognize_state["stage"], VISUAL_RECOGNIZE_STAGE)
        self.assertEqual(len(recognize_state["requests"]), 1)
        self.assertIn("image_url", recognize_state["requests"][0]["body"]["messages"][0]["content"][1])
        self.assertEqual(recognize_state["requests"][0]["prompt_meta"]["image_path"], str(frame_path.relative_to(self.root)))

        vision_payload = {
            "low_value": False,
            "visual_type": "table",
            "title": "测试表格",
            "readability": "high",
            "summary_for_normalize": "图片显示收入 10 亿元、利润 2 亿元。",
            "tables": [
                {
                    "table_title": "财务摘要",
                    "columns": ["指标", "数值"],
                    "rows": [{"cells": ["收入", "10 亿元"]}, {"cells": ["利润", "2 亿元"]}],
                }
            ],
            "key_numbers": [],
            "uncertain_or_unreadable": [],
            "search_terms": ["收入", "利润"],
        }
        self.service.process_vision_recognition_batch_output(
            request=recognize_state["requests"][0],
            response_body={"choices": [{"message": {"content": json.dumps(vision_payload, ensure_ascii=False)}}], "usage": {"total_tokens": 40}},
        )
        self.assertTrue(self.service.finalize_vision_notes_if_ready(item_id))
        notes = (visual_dir / "vision_notes.md").read_text(encoding="utf-8")
        self.assertIn("财务摘要", notes)
        self.assertIn("| 收入 | 10 亿元 |", notes)

    def test_visual_batch_state_blocks_when_ocr_artifact_is_missing(self) -> None:
        item = self._create_video_item()

        with patch.object(self.service, "_extract_and_ocr_frames") as extract_mock:
            state = self.service.batch_state(item)

        extract_mock.assert_not_called()
        self.assertFalse(state["ready"])
        self.assertEqual(state["status"], "needs_visual_extract")
        self.assertEqual(state["stage"], "visual_extract")
        self.assertIn("missing visual OCR artifact", state["error"])

    def test_visual_batch_state_skips_video_item_without_raw_video_asset(self) -> None:
        item = self._create_video_item()
        item_id = str(item["item_id"])
        raw_video = self.root / str(self.db.get_assets(item_id, "raw_video")[0]["rel_path"])
        raw_video.unlink()

        state = self.service.batch_state(item)

        self.assertTrue(state["ready"])
        self.assertEqual(state["status"], "skipped_no_raw_video")
        self.assertEqual(state["requests"], [])

    def test_visual_batch_state_continues_when_ocr_found_no_rows(self) -> None:
        item = self._create_video_item()
        item_id = str(item["item_id"])
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        visual_dir.mkdir(parents=True, exist_ok=True)
        raw_video = self.root / str(self.db.get_assets(item_id, "raw_video")[0]["rel_path"])
        write_json(visual_dir / "scene_frames_manifest.json", {"source_sha256": sha256_file(raw_video), "frame_count": 0})
        write_json(visual_dir / "ocr.json", {"summary": {}, "rows": []})

        state = self.service.batch_state(item)

        self.assertTrue(state["ready"])
        self.assertEqual(state["status"], "no_candidate_frames")
        notes = (visual_dir / "vision_notes.md").read_text(encoding="utf-8")
        self.assertIn("No useful visual evidence selected", notes)

    def test_visual_selection_batch_rejects_non_json_output(self) -> None:
        item = self._create_video_item()
        item_id = str(item["item_id"])
        output_path = item_paths(self.paths, item_id).extracted_dir / "visual" / "selection_outputs" / "bad.json"
        request = {
            "custom_id": f"{item_id}::{VISUAL_SELECT_STAGE}::0001",
            "item_id": item_id,
            "output_path": str(output_path),
            "prompt_meta": {},
        }

        with self.assertRaises(ValueError):
            self.service.process_frame_selection_batch_output(
                request=request,
                response_body={"choices": [{"message": {"content": "not json"}}], "usage": {"total_tokens": 3}},
            )

        self.assertFalse(output_path.exists())


if __name__ == "__main__":
    unittest.main()
