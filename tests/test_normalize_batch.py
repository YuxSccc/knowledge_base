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
from personal_kb.normalize import NormalizationService, PROMPT_PLACEHOLDER, STAGE2_MERGE, _sanitize_source_text_for_prompt
from personal_kb.note_adapter import MarkdownNoteParseError, parse_model_note_markdown
from personal_kb.storage import item_paths, stable_id, write_json


MODEL_MARKDOWN = """# Normalized Note

Schema Version: 3
Canonical Title: 降息周期里的黄金和铜
Source Shape: deep_dive
Coverage Density: deep
Time Sensitivity: medium
Quality Flags:

## Doc Description

这份材料讨论降息周期里黄金、铜和资源股的交易顺序。

## Doc Summary

作者用历史周期说明黄金通常先反应，铜需要等待经济企稳信号。

## Primary Topics
- 降息周期
- 黄金
- 铜

## Secondary Topics
- 紫金矿业

## Canonical Terms
- 黄金
- 原油

## Surface Terms
- 金
- 石油

## Topic Cards

### Topic: 降息周期资产轮动
Types: overview, viewpoint, knowledge
Time Horizon: 几个月
Canonical Terms: 黄金, 铜
Surface Terms: 金, 铜价
Instruments: 黄金, 铜
Entities: 美联储
Evidence Refs: 00:01:00, 00:03:00

Summary:

作者认为降息周期中黄金往往先反应，工业金属需要等经济企稳。

Details:
- 黄金更早受实际利率和避险需求影响。
- 铜价短期可能受衰退交易压制。

Tables:
None.
"""


class NormalizeBatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        (self.root / "prompt").write_text(
            f"你是结构化整理器。\n{PROMPT_PLACEHOLDER}\n请输出 Markdown。",
            encoding="utf-8",
        )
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
        self.service = NormalizationService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tempdir.cleanup()

    def _create_item(self, item_id: str, *, title: str = "测试条目") -> dict[str, object]:
        now = "2026-03-29T10:00:00+08:00"
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "text_document",
                "canonical_key": f"bilibili:{item_id}",
                "source_url": f"https://example.com/{item_id}",
                "title": title,
                "creator_id": None,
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
        (paths.extracted_dir / "transcript_sparse.md").write_text(
            "# Transcript\n\n[00:00:00] sparse 内容。",
            encoding="utf-8",
        )
        loaded = self.db.get_item(item_id)
        assert loaded is not None
        return loaded

    def _write_pending_manifest(self, batch_id: str, items: list[dict[str, object]]) -> Path:
        batch_root = self.service._batch_root()
        request_file = batch_root / f"{batch_id}.jsonl"
        request_file.write_text("", encoding="utf-8")
        manifest_path = batch_root / f"{batch_id}.json"
        manifest = {
            "schema_version": 3,
            "stage": STAGE2_MERGE,
            "batch_id": batch_id,
            "request_file": str(request_file),
            "input_file_id": f"file_{batch_id}",
            "submitted_at": "2026-03-29T10:00:00+08:00",
            "model": self.settings.llm_model,
            "status": "submitted",
            "items": [
                {
                    "custom_id": f"{item['item_id']}::{STAGE2_MERGE}",
                    "item_id": str(item["item_id"]),
                    "title": str(item["title"]),
                    "input_hash": "test_hash",
                    "output_path": str(item_paths(self.paths, str(item["item_id"])).normalized_dir / "model_note.md"),
                    "prompt_meta": {},
                }
                for item in items
            ],
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        for item in items:
            item_id = str(item["item_id"])
            self.db.upsert_normalized_note(
                {
                    "note_id": stable_id("note", item_id),
                    "item_id": item_id,
                    "provider": "dashscope_batch_file",
                    "model_name": self.settings.llm_model,
                    "status": "submitted",
                    "note_json": {"batch_id": batch_id},
                    "generated_at": "2026-03-29T10:00:00+08:00",
                    "updated_at": "2026-03-29T10:00:00+08:00",
                    "error_text": None,
                }
            )
        return manifest_path

    def test_markdown_parser_converts_valid_template(self) -> None:
        parsed = parse_model_note_markdown(MODEL_MARKDOWN)
        self.assertEqual(parsed["canonical_title"], "降息周期里的黄金和铜")
        self.assertEqual(parsed["source_shape"], "deep_dive")
        self.assertEqual(parsed["topic_cards"][0]["types"], ["overview", "viewpoint", "knowledge"])
        self.assertEqual(parsed["topic_cards"][0]["details"][0], "黄金更早受实际利率和避险需求影响。")

    def test_markdown_parser_rejects_invalid_topic_type(self) -> None:
        with self.assertRaises(MarkdownNoteParseError):
            parse_model_note_markdown(MODEL_MARKDOWN.replace("overview, viewpoint, knowledge", "overview, bogus"))

    def test_markdown_parser_converts_v3_tables(self) -> None:
        parsed = parse_model_note_markdown(
            MODEL_MARKDOWN.replace(
                "Tables:\nNone.",
                "Tables:\n#### 产量规划\n| 年份 | 产量 |\n| --- | --- |\n| 2026 | 100 万吨 |\n| 2027 | 120 万吨 |\n| 2028 | 150 万吨 |",
            )
        )
        table = parsed["topic_cards"][0]["tables"][0]
        self.assertEqual(table["title"], "产量规划")
        self.assertEqual(table["columns"], ["年份", "产量"])
        self.assertEqual(table["rows"][1], ["2027", "120 万吨"])

    def test_normalize_input_prefers_full_text_over_sparse(self) -> None:
        item = self._create_item("item_input_priority")
        paths = item_paths(self.paths, str(item["item_id"]))
        (paths.extracted_dir / "transcript.md").write_text("full transcript", encoding="utf-8")
        (paths.extracted_dir / "source_text.md").write_text("source text wins", encoding="utf-8")
        self.assertEqual(self.service._normalize_input_path("item_input_priority").name, "source_text.md")
        (paths.extracted_dir / "source_text.md").unlink()
        self.assertEqual(self.service._normalize_input_path("item_input_priority").name, "transcript.md")

    def test_build_prompt_request_sanitizes_source_double_quotes(self) -> None:
        item = self._create_item("item_sanitize_quotes")
        paths = item_paths(self.paths, "item_sanitize_quotes")
        raw_source = '# Transcript\n\n[00:00:00] 他说 "If...Then" 和 "1+6+N"。'
        paths.extracted_dir.joinpath("transcript_sparse.md").write_text(raw_source, encoding="utf-8")

        input_path = self.service._normalize_input_path(str(item["item_id"]))
        source_text = _sanitize_source_text_for_prompt(input_path.read_text(encoding="utf-8"))
        prompt_text, prompt_meta = self.service._build_stage1_prompt(
            item=item,
            input_path=input_path,
            chunk_text=source_text,
            chunk_index=1,
            chunk_count=1,
        )

        self.assertIn("他说 'If...Then' 和 '1+6+N'。", prompt_text)
        self.assertNotIn('"If...Then"', prompt_text)
        self.assertEqual(prompt_meta["chunk_chars"], len(_sanitize_source_text_for_prompt(raw_source)))

    def test_sync_normalize_writes_model_note_and_v3_structured_note(self) -> None:
        item = self._create_item("item_sync_v2")
        response_payload = {"choices": [{"message": {"content": MODEL_MARKDOWN}}], "usage": {"total_tokens": 10}}
        with patch.object(self.service, "_chat_completion", return_value=response_payload):
            results = self.service.normalize_items([item], use_batch=False)

        self.assertEqual(results[0]["status"], "normalized")
        paths = item_paths(self.paths, "item_sync_v2")
        structured = json.loads((paths.normalized_dir / "structured_note.json").read_text(encoding="utf-8"))
        self.assertEqual(structured["schema_version"], 3)
        self.assertEqual(structured["canonical_terms"], ["黄金", "原油", "铜"])
        self.assertEqual(structured["topic_cards"][0]["topic"], "降息周期资产轮动")
        self.assertTrue((paths.normalized_dir / "model_note.md").exists())

    def test_sync_bad_markdown_persists_raw_without_structured_note(self) -> None:
        item = self._create_item("item_bad_markdown")
        response_payload = {"choices": [{"message": {"content": "# Bad"}}], "usage": {"total_tokens": 10}}
        with patch.object(self.service, "_chat_completion", return_value=response_payload):
            results = self.service.normalize_items([item], use_batch=False)

        self.assertEqual(results[0]["status"], "failed")
        paths = item_paths(self.paths, "item_bad_markdown")
        self.assertFalse((paths.normalized_dir / "structured_note.json").exists())
        raw = json.loads((paths.normalized_dir / "raw_model_output.json").read_text(encoding="utf-8"))
        self.assertIn("Normalized Note", raw["error"])
        note = self.db.get_normalized_note("item_bad_markdown")
        self.assertEqual(note["status"], "failed")

    def test_v1_note_is_stale_and_does_not_skip(self) -> None:
        item = self._create_item("item_v1_stale")
        paths = item_paths(self.paths, "item_v1_stale")
        write_json(paths.normalized_dir / "structured_note.json", {"summary_bullets": ["old"]})
        self.db.upsert_normalized_note(
            {
                "note_id": stable_id("note", "item_v1_stale"),
                "item_id": "item_v1_stale",
                "provider": "old",
                "model_name": "old",
                "status": "succeeded",
                "note_json": {"summary_bullets": ["old"]},
                "generated_at": "2026-03-29T10:00:00+08:00",
                "updated_at": "2026-03-29T10:00:00+08:00",
                "error_text": None,
            }
        )
        with patch.object(self.service, "_chat_completion", return_value={"choices": [{"message": {"content": MODEL_MARKDOWN}}]}):
            results = self.service.normalize_items([item], use_batch=False)
        self.assertEqual(results[0]["status"], "normalized")

    def test_v3_note_skips(self) -> None:
        item = self._create_item("item_v2_skip")
        with patch.object(self.service, "_chat_completion", return_value={"choices": [{"message": {"content": MODEL_MARKDOWN}}]}):
            self.service.normalize_items([item], use_batch=False)
        with patch.object(self.service, "_chat_completion") as chat_mock:
            results = self.service.normalize_items([item], use_batch=False)
        self.assertEqual(results[0]["status"], "skipped")
        chat_mock.assert_not_called()

    def test_batch_submit_creates_manifest_and_submitted_note(self) -> None:
        item = self._create_item("item_batch_submit")
        with (
            patch.object(self.service, "_upload_batch_file", return_value="file_batch_input"),
            patch.object(self.service, "_create_batch", return_value={"id": "batch_submit_1", "status": "validating"}),
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual(results[0]["status"], "submitted")
        manifests = list(self.service._batch_root().glob("*.json"))
        self.assertEqual(len(manifests), 1)
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        request_payload = json.loads(Path(manifest["request_file"]).read_text(encoding="utf-8").strip())
        self.assertEqual(request_payload["custom_id"], "item_batch_submit::stage1_text::0001")
        self.assertIn("sparse 内容", request_payload["body"]["messages"][0]["content"])
        note = self.db.get_normalized_note("item_batch_submit")
        self.assertEqual(note["status"], "submitted")

    def test_collect_completed_batch_writes_model_note_and_moves_manifest(self) -> None:
        item = self._create_item("item_completed")
        manifest_path = self._write_pending_manifest("batch_completed_1", [item])
        batch_payload = {"id": "batch_completed_1", "status": "completed", "output_file_id": "file_output_1", "error_file_id": None}
        output_text = json.dumps(
            {
                "custom_id": f"{item['item_id']}::{STAGE2_MERGE}",
                "response": {"body": {"choices": [{"message": {"content": MODEL_MARKDOWN}}]}},
            },
            ensure_ascii=False,
        )

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_download_file_text", return_value=output_text),
        ):
            results = self.service._collect_batch_updates()

        self.assertEqual(results[0]["status"], "normalized")
        paths = item_paths(self.paths, "item_completed")
        structured = json.loads((paths.normalized_dir / "structured_note.json").read_text(encoding="utf-8"))
        self.assertEqual(structured["schema_version"], 3)
        self.assertTrue((paths.normalized_dir / "model_note.md").exists())
        self.assertFalse(manifest_path.exists())
        self.assertTrue(self.service._completed_manifest_path(manifest_path.name).exists())

    def test_batch_rerun_returns_pending_batch_without_resubmitting(self) -> None:
        item = self._create_item("item_pending_rerun")
        self._write_pending_manifest("batch_pending_rerun", [item])
        batch_payload = {"id": "batch_pending_rerun", "status": "in_progress", "request_counts": {"total": 1}}
        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_submit_batch_requests") as submit_mock,
        ):
            results = self.service.normalize_items([item], use_batch=True)
        self.assertEqual(results[0]["status"], "submitted")
        self.assertEqual(results[0]["reason"], "pending_batch")
        submit_mock.assert_not_called()

    def test_sync_normalize_abandons_pending_batch_and_keeps_sync_result(self) -> None:
        item = self._create_item("item_sync_wins")
        self._write_pending_manifest("batch_sync_old", [item])
        batch_payload = {"id": "batch_sync_old", "status": "in_progress", "request_counts": {"total": 1}}
        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_chat_completion", return_value={"choices": [{"message": {"content": MODEL_MARKDOWN}}]}),
        ):
            results = self.service.normalize_items([item], use_batch=False)
        self.assertEqual(results[0]["status"], "normalized")
        self.assertEqual(self.service._pending_item_batches(), {})

    def test_delete_note_removes_model_note(self) -> None:
        item = self._create_item("item_delete_note")
        with patch.object(self.service, "_chat_completion", return_value={"choices": [{"message": {"content": MODEL_MARKDOWN}}]}):
            self.service.normalize_items([item], use_batch=False)
        paths = item_paths(self.paths, "item_delete_note")
        result = self.service.delete_notes(["item_delete_note"])
        self.assertEqual(result["count"], 1)
        self.assertFalse((paths.normalized_dir / "model_note.md").exists())
        self.assertFalse((paths.normalized_dir / "structured_note.json").exists())


if __name__ == "__main__":
    unittest.main()
