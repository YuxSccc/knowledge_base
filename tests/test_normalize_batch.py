from __future__ import annotations

import json
import multiprocessing
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.normalize import NormalizationService, PROMPT_PLACEHOLDER, STAGE1_TEXT, STAGE2_MERGE, _sanitize_source_text_for_prompt
from personal_kb.normalization.backends import CodexSubagentStageRunner, StageExecutionResult, parse_codex_token_usage
from personal_kb.note_adapter import MarkdownNoteParseError, canonicalize_model_note, parse_model_note_markdown
from personal_kb.storage import item_paths, stable_id, write_json
from personal_kb.visual_extraction import VISUAL_RECOGNIZE_STAGE, VISUAL_SELECT_STAGE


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


def _normalize_in_process(
    root: Path,
    settings: Settings,
    item: dict[str, object],
    *,
    use_batch: bool,
    batch_id: str,
    provider_called: Any,
    release: Any,
    results: Any,
) -> None:
    paths = AppPaths.from_root(root)
    db = Database(paths.meta_db)
    service = NormalizationService(root=root, paths=paths, settings=settings, db=db)

    def vendor_call() -> None:
        provider_called.set()
        if release is not None and not release.wait(timeout=20):
            raise RuntimeError("test did not release the first process")

    def upload(_request_file: Path) -> str:
        vendor_call()
        return "input-file"

    def complete(_prompt: str, *, model: str) -> dict[str, object]:
        vendor_call()
        return {"choices": [{"message": {"content": MODEL_MARKDOWN}}]}

    try:
        with (
            patch.object(service, "_upload_batch_file", side_effect=upload),
            patch.object(service, "_create_batch", return_value={"id": batch_id, "status": "queued"}),
            patch.object(service, "_get_batch", return_value={"status": "queued"}),
            patch.object(service, "_chat_completion", side_effect=complete),
        ):
            results.put((batch_id, service.normalize_items([item], use_batch=use_batch)))
    finally:
        db.close()


def _collect_in_process(
    root: Path, settings: Settings, item_id: str, download_started: Any, release: Any, results: Any
) -> None:
    paths = AppPaths.from_root(root)
    db = Database(paths.meta_db)
    service = NormalizationService(root=root, paths=paths, settings=settings, db=db)

    def download(_file_id: str) -> str:
        download_started.set()
        if not release.wait(timeout=20):
            raise RuntimeError("test did not release download")
        return json.dumps(
            {
                "custom_id": f"{item_id}::{STAGE2_MERGE}",
                "response": {"body": {"choices": [{"message": {"content": MODEL_MARKDOWN}}]}},
            }
        )

    try:
        with (
            patch.object(service, "_get_batch", return_value={"status": "completed", "output_file_id": "output"}),
            patch.object(service, "_download_file_text", side_effect=download),
        ):
            results.put(service.collect_batch_updates())
    finally:
        db.close()


INSIGHTS_MARKDOWN = """# Normalized Note

讲者讨论了两次亲自验证的经验。

## 工具做完后为什么闲置

工具可以自动挑照片，仍需手动取卡。[00:12:00]

他后来把精力放到输入环节。[00:13:20]

## 新模型如何比较

他用同一项旧任务比较两版配置。
"""


class FakeStageRunner:
    provider = "codex_subagent"
    model_name = "codex_subagent:gpt-5.5"

    def __init__(self, *, stage2_content: str = MODEL_MARKDOWN) -> None:
        self.stage2_content = stage2_content
        self.stage1_calls = 0
        self.stage2_calls = 0

    def run_stage1(self, *, item_id: str, prompt_text: str, prompt_meta: dict[str, object], output_path: Path) -> StageExecutionResult:
        self.stage1_calls += 1
        return StageExecutionResult(
            content="# Stage1 Chunk Note\n\n## Chunk Summary\nCodex 第一阶段完成。\n",
            raw_payload={"provider": "codex_subagent", "model": "codex_subagent:gpt-5.5"},
            usage_json={},
            metadata_json={**prompt_meta, "usage_estimated": True, "estimated_prompt_tokens": 123},
            provider="codex_subagent",
            model_name="codex_subagent:gpt-5.5",
        )

    def run_stage2(self, *, item_id: str, prompt_text: str, prompt_meta: dict[str, object], output_path: Path) -> StageExecutionResult:
        self.stage2_calls += 1
        return StageExecutionResult(
            content=self.stage2_content,
            raw_payload={"provider": "codex_subagent", "model": "codex_subagent:gpt-5.5"},
            usage_json={},
            metadata_json={**prompt_meta, "usage_estimated": True, "estimated_prompt_tokens": 456},
            provider="codex_subagent",
            model_name="codex_subagent:gpt-5.5",
        )


class ParallelStageRunner(FakeStageRunner):
    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._stage2_active = 0
        self.parallel_stage2_seen = threading.Event()

    def run_stage2(self, *, item_id: str, prompt_text: str, prompt_meta: dict[str, object], output_path: Path) -> StageExecutionResult:
        with self._lock:
            self._stage2_active += 1
            if self._stage2_active >= 2:
                self.parallel_stage2_seen.set()
        try:
            self.parallel_stage2_seen.wait(timeout=0.5)
            return super().run_stage2(item_id=item_id, prompt_text=prompt_text, prompt_meta=prompt_meta, output_path=output_path)
        finally:
            with self._lock:
                self._stage2_active -= 1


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

    def _create_item(self, item_id: str, *, title: str = "测试条目", source_type: str = "text_document") -> dict[str, object]:
        now = "2026-03-29T10:00:00+08:00"
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": source_type,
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

    def test_insights_single_pass_keeps_all_speech_and_searchable_paragraphs(self) -> None:
        self._create_item("item_voice", source_type="bilibili_video")
        self.db.set_normalize_mode(["item_voice"], "insights")
        item = self.db.get_item("item_voice")
        files = item_paths(self.paths, "item_voice")
        (files.extracted_dir / "transcript.md").write_text("逐句时间戳" * 10000)
        runner = FakeStageRunner(stage2_content=INSIGHTS_MARKDOWN)
        self.service.stage_runner = runner
        with (
            patch.object(runner, "run_stage2", wraps=runner.run_stage2) as finish,
            patch.object(self.service, "_ensure_visual_state", return_value={"content": "画面补充"}),
        ):
            result = self.service.normalize_items([item])
        self.assertEqual(result[0]["status"], "normalized")
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (0, 1))
        prompt = finish.call_args.kwargs["prompt_text"]
        self.assertIn("sparse 内容", prompt)
        self.assertIn("画面补充", prompt)
        self.assertNotIn("投研", prompt)
        self.assertEqual(finish.call_args.kwargs["prompt_meta"]["text_passes"], 1)
        self.assertFalse(self.service._stage1_manifest_path("item_voice").exists())
        note = self.db.get_normalized_note("item_voice")["note_json"]
        self.assertEqual(note["normalize_mode"], "insights")
        self.assertEqual(note["schema_version"], 3)
        self.assertEqual(len(note["topic_cards"]), 2)
        card = note["topic_cards"][0]
        self.assertIn("取卡", card["summary"])
        self.assertEqual(card["details"], ["他后来把精力放到输入环节。[00:13:20]"])
        self.assertEqual(card["evidence_refs"], ["00:12:00", "00:13:20"])
        self.assertEqual(self.service.normalize_items([item])[0]["status"], "skipped")
        self.db.set_normalize_mode(["item_voice"], "research")
        self.assertEqual(self.db.get_item("item_voice")["normalize_mode"], "insights")

    def _long_research(self, item_id: str, *, source_type: str = "text_document") -> dict[str, object]:
        """Above the direct limit but small enough for one resumable extraction."""
        item = self._create_item(item_id, source_type=source_type)
        self.service._normalize_input_path(item_id).write_text("研" * 40_001, encoding="utf-8")
        return item

    def test_research_routes_at_the_inclusive_limit_using_the_full_text(self) -> None:
        for length, chunks in [(39_999, 0), (40_000, 0), (40_001, 1), (48_001, 2)]:
            with self.subTest(length=length):
                passes = 2 if chunks else 1
                item_id = f"item_length_{length}"
                item = self._create_item(item_id, source_type="tencent_meeting_recording")
                text = "报告开始" + "研" * (length - 8) + "报告结束"
                files = item_paths(self.paths, item_id)
                (files.extracted_dir / "transcript.md").write_text("  " + text + "\n", encoding="utf-8")
                runner = FakeStageRunner()
                self.service.stage_runner = runner
                with (
                    patch.object(runner, "run_stage2", wraps=runner.run_stage2) as finish,
                    patch.object(self.service, "_ensure_visual_state", return_value={"content": "图表证据"}),
                ):
                    self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")
                self.assertEqual(runner.stage1_calls, chunks)
                self.assertEqual(runner.stage2_calls, 1)
                self.assertEqual(self.service._stage1_manifest_path(item_id).exists(), passes == 2)
                prompt = finish.call_args.kwargs["prompt_text"]
                self.assertIn("图表证据", prompt)
                self.assertNotIn("sparse 内容", prompt)
                final_run, = (r for r in self.db.list_normalize_stage_runs(item_id) if r["stage"] == STAGE2_MERGE)
                self.assertEqual(final_run["metadata_json"]["text_passes"], passes)
                self.assertEqual(final_run["metadata_json"]["stage1_chunks"], chunks)
                if passes == 1:
                    self.assertIn(text, prompt)
                    self.assertNotIn("Stage1", prompt)
                else:
                    self.assertIn("第一阶段完成", prompt)
                    self.assertNotIn("报告开始", prompt)

    def test_research_pass_limit_is_independent_of_extraction_chunk_size(self) -> None:
        item = self._create_item("item_limit")
        self.service.settings = Settings.from_mapping(self.root, {
            "KB_NORMALIZE_SINGLE_PASS_CHARS": "6000",
            "KB_NORMALIZE_CHUNK_CHARS": "4000",
        })
        path = self.service._normalize_input_path("item_limit")
        path.write_text("研" * 6000, encoding="utf-8")
        self.assertEqual(self.service._prepare_text(item, use_batch=True), ([], "研" * 6000))
        path.write_text("研" * 6001, encoding="utf-8")
        requests, direct = self.service._prepare_text(item, use_batch=True)
        self.assertIsNone(direct)
        self.assertEqual([r["prompt_meta"]["chunk_chars"] for r in requests], [4000, 2001])

    def test_direct_batch_waits_for_visual_evidence_without_submitting_text_extraction(self) -> None:
        item = self._create_item("item_direct_video", source_type="bilibili_video")
        selecting = {"ready": False, "stage": VISUAL_SELECT_STAGE, "status": "needs_selection", "requests": [
            {"item_id": item["item_id"]}
        ]}
        with (
            patch.object(self.service, "_visual_batch_state", side_effect=[selecting, {"ready": True}]),
            patch.object(self.service, "_visual_state", return_value={"content": "视觉补充"}),
            patch.object(self.service, "_submit_batch_requests", return_value=("batch", self.root)) as submit,
        ):
            self.service.normalize_items([item], use_batch=True)
            self.service.normalize_items([item], use_batch=True)
        self.assertEqual([c.kwargs["stage"] for c in submit.call_args_list], [VISUAL_SELECT_STAGE, STAGE2_MERGE])
        prompt = submit.call_args.kwargs["requests"][0]["prompt_text"]
        self.assertIn("视觉补充", prompt)
        self.assertIn("sparse 内容", prompt)
        self.assertFalse(self.service._stage1_manifest_path("item_direct_video").exists())

    def test_short_research_ignores_old_intermediate_files(self) -> None:
        item = self._long_research("item_existing")
        self._write_ready_stage1("item_existing", content="过时的中间稿")
        self.service._normalize_input_path("item_existing").write_text("新原文", encoding="utf-8")
        runner = FakeStageRunner()
        self.service.stage_runner = runner
        with patch.object(runner, "run_stage2", wraps=runner.run_stage2) as finish:
            self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")
        self.assertIn("新原文", finish.call_args.kwargs["prompt_text"])
        self.assertNotIn("过时的中间稿", finish.call_args.kwargs["prompt_text"])
        self.assertEqual(runner.stage1_calls, 0)

    def test_existing_two_pass_note_is_untouched_even_if_new_route_would_be_direct(self) -> None:
        item = self._long_research("item_done")
        runner = FakeStageRunner()
        self.service.stage_runner = runner
        self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (1, 1))
        before = self.db.get_normalized_note("item_done")
        self.service._normalize_input_path("item_done").write_text("短原文", encoding="utf-8")
        with patch.object(self.service, "_text_input", side_effect=AssertionError("should skip first")):
            for backend, batch in [("openai_compatible", False), ("openai_compatible", True), ("codex_subagent", True)]:
                self.service.settings = replace(self.settings, normalize_backend=backend)
                result = self.service.normalize_items([item], use_batch=batch)
                self.assertEqual(result[0]["reason"], "already_normalized_v3")
        self.assertEqual(self.db.get_normalized_note("item_done"), before)
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (1, 1))

    def test_insights_long_input_retries_whole_text_without_extracting_or_truncating(self) -> None:
        item = self._create_item("item_long")
        item["normalize_mode"] = "insights"
        text = "开场经历" + "作者经历\n" * 20_000 + "[02:30:00] 结尾反例"
        (item_paths(self.paths, "item_long").extracted_dir / "source_text.md").write_text(text, encoding="utf-8")
        runner = FakeStageRunner(stage2_content="# Normalized Note\n\n只有导读")
        self.service.stage_runner = runner
        with (
            patch.object(runner, "run_stage2", wraps=runner.run_stage2) as finish,
            patch.object(self.service, "_split_text", side_effect=AssertionError("insights should never split")),
        ):
            self.assertEqual(self.service.normalize_items([item])[0]["status"], "failed")
            self.assertNotEqual(self.db.get_normalized_note("item_long")["status"], "succeeded")
            runner.stage2_content = INSIGHTS_MARKDOWN
            self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (0, 2))
        for call in finish.call_args_list:
            self.assertEqual(call.kwargs["prompt_meta"]["text_passes"], 1)
            self.assertIn(text, call.kwargs["prompt_text"])
            self.assertNotIn("投研", call.kwargs["prompt_text"])
        self.assertFalse(self.service._stage1_manifest_path("item_long").exists())

    def test_batch_and_codex_queue_route_research_and_insights_independently(self) -> None:
        short = self._create_item("item_short")
        report = self._long_research("item_report")
        talk = self._long_research("item_talk")
        talk["normalize_mode"] = "insights"
        self.service._normalize_input_path("item_talk").write_text("谈话" * 30_000 + "结尾", encoding="utf-8")
        with patch.object(self.service, "_submit_batch_requests", return_value=("batch", self.root)) as submit:
            self.service.normalize_items([short, report, talk], use_batch=True)
        stages = {call.kwargs["stage"]: call.kwargs["requests"] for call in submit.call_args_list}
        self.assertEqual([r["item_id"] for r in stages[STAGE1_TEXT]], ["item_report"])
        direct = stages[STAGE2_MERGE]
        self.assertEqual([r["item_id"] for r in direct], ["item_short", "item_talk"])
        self.assertEqual([r["prompt_meta"]["normalize_mode"] for r in direct], ["research", "insights"])
        self.assertIn("sparse 内容", direct[0]["prompt_text"])
        self.assertIn("结尾", direct[1]["prompt_text"])
        self.service.settings = replace(self.settings, normalize_backend="codex_subagent", codex_workers=1)
        runner = FakeStageRunner()
        self.service.stage_runner = runner
        results = self.service.normalize_items([short, report], use_batch=True)
        self.assertEqual([r["status"] for r in results], ["normalized", "normalized"])
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (1, 2))
        runner.stage2_content = INSIGHTS_MARKDOWN
        self.assertEqual(self.service.normalize_items([talk], use_batch=True)[0]["status"], "normalized")
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (1, 3))

    def test_insights_codex_queue_and_api_batch_both_go_direct(self) -> None:
        item = self._create_item("item_direct")
        item["normalize_mode"] = "insights"
        runner = FakeStageRunner(stage2_content=INSIGHTS_MARKDOWN)
        self.service.stage_runner = runner
        with patch.object(self.service, "_submit_batch_requests", return_value=("batch", self.root)) as submit:
            self.service.normalize_items([item], use_batch=True)
        submit.assert_called_once()
        self.assertEqual(submit.call_args.kwargs["stage"], STAGE2_MERGE)
        requests = submit.call_args.kwargs["requests"]
        self.assertIn("sparse 内容", requests[0]["prompt_text"])
        results = self.service._process_completed_stage2_batch(
            {"batch_id": "batch", "items": requests},
            [{"custom_id": requests[0]["custom_id"], "response": {"body": {
                "choices": [{"message": {"content": INSIGHTS_MARKDOWN}}]
            }}}],
            [],
        )
        self.assertEqual(results[0]["status"], "normalized")
        self.assertEqual(self.db.get_normalized_note("item_direct")["note_json"]["normalize_mode"], "insights")
        item2 = self._create_item("item_queue")
        item2["normalize_mode"] = "insights"
        self.service.settings = replace(self.settings, normalize_backend="codex_subagent")
        self.assertEqual(self.service.normalize_items([item2], use_batch=True)[0]["status"], "normalized")
        self.assertEqual((runner.stage1_calls, runner.stage2_calls), (0, 1))

    def _write_ready_stage1(self, item_id: str, *, content: str = "# Stage1 Chunk Note\n\n## Chunk Summary\n已完成第一阶段。\n") -> None:
        item = self.db.get_item(item_id)
        requests, _ = self.service._prepare_text(item, use_batch=True)
        manifest = {"model": self.settings.llm_model, "batch_id": "fixture-stage1", "items": requests}
        output = [
            {
                "custom_id": request["custom_id"],
                "response": {"body": {"choices": [{"message": {"content": content}}]}},
            }
            for request in requests
        ]
        self.service._process_completed_stage1_batch(manifest, output, [])

    def _write_pending_manifest(self, batch_id: str, items: list[dict[str, object]], *, stage: str = STAGE2_MERGE) -> Path:
        batch_root = self.service._batch_root()
        request_file = batch_root / f"{batch_id}.jsonl"
        request_file.write_text("", encoding="utf-8")
        manifest_path = batch_root / f"{batch_id}.json"
        manifest = {
            "schema_version": 3,
            "stage": stage,
            "batch_id": batch_id,
            "request_file": str(request_file),
            "input_file_id": f"file_{batch_id}",
            "submitted_at": "2026-03-29T10:00:00+08:00",
            "model": self.settings.llm_model,
            "status": "submitted",
            "items": [
                {
                    "custom_id": f"{item['item_id']}::{stage}",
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

    def test_local_document_uses_inferred_metadata_when_missing(self) -> None:
        markdown = MODEL_MARKDOWN.replace(
            "Canonical Title: 降息周期里的黄金和铜",
            "Canonical Title: 降息周期里的黄金和铜\nInferred Creator: 李四\nInferred Organizations: 摩根大通, JPMorgan",
        )
        note = canonicalize_model_note(
            markdown,
            item={
                "item_id": "item_doc",
                "title": "报告.pdf",
                "source_type": "pdf_document",
                "source_native": {},
            },
            generated_at="2026-05-23T00:00:00+08:00",
        )
        self.assertEqual(note["creator"], "")
        self.assertEqual(note["inferred_creator"], "李四")
        self.assertEqual(note["inferred_organizations"], ["摩根大通", "JPMorgan"])
        self.assertEqual(note["organizations"], ["摩根大通", "JPMorgan"])

    def test_non_document_does_not_use_inferred_metadata(self) -> None:
        markdown = MODEL_MARKDOWN.replace(
            "Canonical Title: 降息周期里的黄金和铜",
            "Canonical Title: 降息周期里的黄金和铜\nInferred Creator: 李四\nInferred Organizations: 摩根大通",
        )
        note = canonicalize_model_note(
            markdown,
            item={
                "item_id": "item_video",
                "title": "视频",
                "source_type": "bilibili_video",
                "creator_name": "UP主",
                "source_native": {},
            },
            generated_at="2026-05-23T00:00:00+08:00",
        )
        self.assertEqual(note["creator"], "UP主")
        self.assertEqual(note["inferred_creator"], "")
        self.assertEqual(note["inferred_organizations"], [])
        self.assertEqual(note["organizations"], [])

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

    def test_parse_codex_token_usage_from_cli_tail(self) -> None:
        self.assertEqual(parse_codex_token_usage("anything\ntokens used\n42,007\n"), {"total_tokens": 42007})
        self.assertEqual(parse_codex_token_usage("no usage here"), {})

    def test_codex_runner_accepts_marked_output_from_nonzero_exit(self) -> None:
        disk = self.root / "volume"
        disk.mkdir()
        self.paths.tool_cache_dir.rmdir()
        self.paths.tool_cache_dir.symlink_to(disk, target_is_directory=True)
        runner = CodexSubagentStageRunner(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, codex_bin="/bin/echo", codex_model="gpt-5.5", codex_reasoning_effort="high"),
        )

        def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            output_path = Path(command[command.index("-o") + 1])
            self.assertTrue(output_path.is_relative_to(disk.resolve()))
            output_path.write_text("# Stage1 Chunk Note\n\n## Chunk Summary\n已生成。\n", encoding="utf-8")
            return subprocess.CompletedProcess(command, 1, stdout="tokens used\n123\n", stderr="transient shutdown")

        with patch("personal_kb.normalization.backends.subprocess.run", side_effect=fake_run):
            result = runner.run_stage1(
                item_id="item_codex_nonzero",
                prompt_text="prompt",
                prompt_meta={"prompt_sha256": "abc"},
                output_path=self.root / "unused.md",
            )

        self.assertIn("# Stage1 Chunk Note", result.content)
        self.assertEqual(result.metadata_json["accepted_nonzero_exit"], 1)
        self.assertEqual(result.usage_json, {"total_tokens": 123})

    def test_codex_runner_failure_records_run_dir(self) -> None:
        runner = CodexSubagentStageRunner(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, codex_bin="/bin/echo", codex_model="gpt-5.5", codex_reasoning_effort="high"),
        )
        completed = subprocess.CompletedProcess(["codex"], 1, stdout="", stderr="Transport channel closed")

        with patch("personal_kb.normalization.backends.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(RuntimeError, r"run_dir=.*codex_normalize_runs") as raised:
                runner.run_stage1(
                    item_id="item_codex_failure",
                    prompt_text="prompt",
                    prompt_meta={"prompt_sha256": "def"},
                    output_path=self.root / "unused.md",
                )

        message = str(raised.exception)
        run_dir = Path(message.split("run_dir=", 1)[1].split(":", 1)[0])
        failure_path = run_dir / "failure.json"
        self.assertTrue(failure_path.exists())
        failure = json.loads(failure_path.read_text(encoding="utf-8"))
        self.assertEqual(failure["exit_code"], 1)
        self.assertEqual(failure["model"], "codex_subagent:gpt-5.5")
        self.assertEqual(failure["stderr_tail"], "Transport channel closed")

    def test_stage2_prompt_excludes_ads_and_personal_chatter_cards(self) -> None:
        item = self._create_item("item_stage2_prompt_rules")
        prompt_text, prompt_meta = self.service._build_stage2_prompt(
            item=item,
            text=[{"chunk_index": 1, "content": "# Stage1 Chunk Note\n\n## Chunk Summary\n包含投研内容和广告。"}],
            visual_state={"status": "skipped_no_video", "content": ""},
        )

        self.assertIn("不要为广告", prompt_text)
        self.assertIn("纯生活闲聊", prompt_text)
        self.assertIn("除非它直接改变投研判断", prompt_text)
        self.assertEqual(prompt_meta["prompt_source"], "normalize_v3_stage2_merge")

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

    def test_codex_failure_identifies_the_model_for_sync_and_queue(self) -> None:
        service = NormalizationService(
            root=self.root, paths=self.paths, db=self.db,
            settings=replace(self.settings, normalize_backend="codex_subagent", codex_model="gpt-6.2-sol"),
        )
        for use_batch in (False, True):
            with self.subTest(use_batch=use_batch):
                item_id = f"codex_failure_{use_batch}"
                item = self._long_research(item_id) if use_batch else self._create_item(item_id)
                stage = "run_stage1" if use_batch else "run_stage2"
                with patch.object(service.stage_runner, stage, side_effect=RuntimeError("provider offline")):
                    result = service.normalize_items([item], use_batch=use_batch)
                self.assertEqual(result[0]["error"], "provider offline")
                note = self.db.get_normalized_note(item_id)
                self.assertEqual(note["provider"], "codex_subagent")
                self.assertEqual(note["model_name"], "codex_subagent:gpt-6.2-sol")

    def test_api_failure_identifies_request_model_but_missing_input_has_no_model(self) -> None:
        item = self._create_item("api_failure")
        with patch.object(self.service, "_chat_completion", side_effect=RuntimeError("API failed")) as chat:
            self.service.normalize_items([item])
        note = self.db.get_normalized_note("api_failure")
        self.assertEqual(note["provider"], "openai_compatible_chat")
        self.assertEqual(note["model_name"], chat.call_args.kwargs["model"])
        self.service._normalize_input_path("api_failure").unlink()
        self.service.normalize_items([item])
        note = self.db.get_normalized_note("api_failure")
        self.assertEqual((note["provider"], note["model_name"]), ("unknown", "unknown"))

    def test_invalid_output_keeps_the_model_reported_by_the_stage(self) -> None:
        self.service.stage_runner = FakeStageRunner(stage2_content="invalid")
        self.service.normalize_items([self._create_item("invalid_output")])
        note = self.db.get_normalized_note("invalid_output")
        self.assertEqual(note["status"], "failed")
        self.assertEqual((note["provider"], note["model_name"]), ("codex_subagent", "codex_subagent:gpt-5.5"))

    def test_failed_batch_uses_submitted_model_or_unknown(self) -> None:
        for model in ("previous-vision-model", None):
            with self.subTest(model=model):
                item_id = f"batch_failure_{model}"
                self._create_item(item_id)
                manifest = {"stage": VISUAL_SELECT_STAGE, "model": model, "items": [{"item_id": item_id}]}
                self.service._process_failed_manifest_items(manifest, "failure")
                note = self.db.get_normalized_note(item_id)
                self.assertEqual(note["provider"], "dashscope_batch_file")
                self.assertEqual(note["model_name"], model or "unknown")
                self.assertEqual(self.db.list_normalize_stage_runs(item_id)[0]["model"], model or "unknown")

    def test_invalid_batch_output_without_manifest_model_does_not_use_current_settings(self) -> None:
        self._create_item("invalid_batch")
        request = {"custom_id": "one", "item_id": "invalid_batch"}
        manifest = {"batch_id": "old", "items": [request]}
        response = {"model": "original-model", "choices": [{"message": {"content": "invalid"}}]}
        payload = {"custom_id": "one", "response": {"body": response}}
        self.service._process_completed_stage2_batch(manifest, [payload], [])
        raw = item_paths(self.paths, "invalid_batch").normalized_dir / "raw_model_output.json"
        self.assertEqual(json.loads(raw.read_text())["model"], "original-model")
        self.assertEqual(self.db.get_normalized_note("invalid_batch")["model_name"], "original-model")

    def test_visual_failure_reports_selection_model_even_with_codex_text_backend(self) -> None:
        service = NormalizationService(
            root=self.root, paths=self.paths, db=self.db,
            settings=replace(self.settings, normalize_backend="codex_subagent", visual_frame_selection_model="select"),
        )
        item = self._create_item("visual_failure", source_type="bilibili_video")
        with (
            patch.object(service.visual, "_raw_video_path", return_value=self.root / "prompt"),
            patch.object(service.visual, "_load_current_ocr_rows", return_value={"ready": True, "rows": [{}]}),
            patch.object(service.visual, "_select_frames", side_effect=RuntimeError("vision failed")),
        ):
            result = service.normalize_items([item])
        self.assertEqual(result[0]["error"], "vision failed")
        note = self.db.get_normalized_note("visual_failure")
        self.assertEqual((note["provider"], note["model_name"]), ("openai_compatible_chat", "select"))

    def test_codex_backend_sync_marks_provider_and_stales_index_status(self) -> None:
        item = self._create_item("item_codex_sync")
        self.db.upsert_item_index_status(
            {
                "item_id": "item_codex_sync",
                "backend": "elasticsearch",
                "status": "succeeded",
                "indexed_at": "2026-03-29T10:00:00+08:00",
                "note_updated_at": "2026-03-29T10:00:00+08:00",
                "document_count": 1,
                "error_text": None,
                "updated_at": "2026-03-29T10:00:00+08:00",
            }
        )
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent"),
            db=self.db,
        )
        fake_runner = FakeStageRunner()
        service.stage_runner = fake_runner

        results = service.normalize_items([item], use_batch=False)

        self.assertEqual(results[0]["status"], "normalized")
        note = self.db.get_normalized_note("item_codex_sync")
        self.assertEqual(note["provider"], "codex_subagent")
        self.assertEqual(note["model_name"], "codex_subagent:gpt-5.5")
        self.assertIsNone(self.db.get_item_index_status("item_codex_sync"))
        self.assertEqual(fake_runner.stage1_calls, 0)
        self.assertEqual(fake_runner.stage2_calls, 1)

    def test_codex_batch_uses_local_queue_without_remote_batch_manifest(self) -> None:
        item = self._create_item("item_codex_batch")
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent", llm_base_url="", llm_api_key="", codex_workers=2),
            db=self.db,
        )
        service.stage_runner = FakeStageRunner()
        with patch.object(service, "_submit_batch_requests") as submit_mock:
            results = service.normalize_items([item], use_batch=True)

        submit_mock.assert_not_called()
        self.assertEqual(results[0]["status"], "normalized")
        self.assertEqual(results[0]["queue"], "codex_subagent")
        self.assertEqual(results[0]["workers"], 2)
        self.assertEqual(list(service._batch_root().glob("*.json")), [])

    def test_codex_batch_preserves_pending_remote_manifest(self) -> None:
        item = self._create_item("item_codex_pending", source_type="tencent_meeting_recording")
        manifest_path = self._write_pending_manifest("batch_codex_pending", [item], stage=VISUAL_SELECT_STAGE)
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent"),
            db=self.db,
        )
        runner = FakeStageRunner()
        service.stage_runner = runner

        with (
            patch.object(service, "_get_batch", return_value={"id": "batch_codex_pending", "status": "in_progress"}),
            patch.object(service, "_submit_batch_requests") as submit_mock,
        ):
            results = service.normalize_items([item], use_batch=True)

        self.assertTrue(manifest_path.exists())
        self.assertEqual(results[0]["status"], "submitted")
        self.assertEqual(results[0]["stage"], VISUAL_SELECT_STAGE)
        self.assertEqual(results[0]["reason"], "pending_batch")
        self.assertEqual(runner.stage1_calls, 0)
        self.assertEqual(runner.stage2_calls, 0)
        submit_mock.assert_not_called()

    def test_codex_batch_uses_worker_parallelism(self) -> None:
        items = [self._create_item("item_codex_parallel_a"), self._create_item("item_codex_parallel_b")]
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent", llm_base_url="", llm_api_key="", codex_workers=2),
            db=self.db,
        )
        runner = ParallelStageRunner()
        service.stage_runner = runner

        results = service.normalize_items(items, use_batch=True)

        self.assertTrue(runner.parallel_stage2_seen.is_set())
        self.assertEqual(sum(1 for row in results if row.get("status") == "normalized"), 2)
        self.assertEqual(self.db.get_normalized_note("item_codex_parallel_a")["provider"], "codex_subagent")
        self.assertEqual(self.db.get_normalized_note("item_codex_parallel_b")["provider"], "codex_subagent")

    def test_codex_batch_serializes_visual_batch_state(self) -> None:
        items = [self._create_item("item_codex_visual_lock_a"), self._create_item("item_codex_visual_lock_b")]
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent", llm_base_url="", llm_api_key="", codex_workers=2),
            db=self.db,
        )
        service.stage_runner = FakeStageRunner()
        active = 0
        max_active = 0
        lock = threading.Lock()

        def slow_visual_state(instance: NormalizationService, item: dict[str, object]) -> dict[str, object]:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(0.05)
                return {"ready": True, "status": "skipped_no_video", "content": "", "path": None}
            finally:
                with lock:
                    active -= 1

        with patch.object(NormalizationService, "_visual_batch_state", slow_visual_state):
            results = service.normalize_items(items, use_batch=True)

        self.assertEqual(max_active, 1)
        self.assertEqual(sum(1 for row in results if row.get("status") == "normalized"), 2)

    def test_codex_collect_only_without_remote_pending_does_not_require_llm_config(self) -> None:
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent", llm_base_url="", llm_api_key=""),
            db=self.db,
        )

        self.assertEqual(service.collect_batch_updates(), [])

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

    def test_missing_structured_file_is_rebuilt_without_replacing_a_successful_v3_note(self) -> None:
        item_id = "item_restore_file"
        item = self._create_item(item_id)
        runner = FakeStageRunner()
        self.service.stage_runner = runner
        self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")
        note = self.db.get_normalized_note(item_id)
        self.db.upsert_item_index_status(
            {"item_id": item_id, "status": "succeeded", "updated_at": note["updated_at"]}
        )
        index = self.db.get_item_index_status(item_id)
        directory = item_paths(self.paths, item_id).normalized_dir
        structured = directory / "structured_note.json"
        raw = directory / "raw_model_output.json"
        raw.unlink()
        for backend, batch in [("openai_compatible", False), ("openai_compatible", True), ("codex_subagent", True)]:
            with (
                self.subTest(backend=backend, batch=batch),
                patch.object(self.service, "_submit_batch_requests", return_value=("unexpected", None)) as submit,
            ):
                structured.unlink(missing_ok=True)
                self.service.settings = replace(self.settings, normalize_backend=backend)
                result = self.service.normalize_items([item], use_batch=batch)
                self.assertEqual(result[0].get("reason"), "already_normalized_v3")
                self.assertEqual(json.loads(structured.read_text(encoding="utf-8")), note["note_json"])
                self.assertFalse(raw.exists())
                self.assertEqual(self.db.get_normalized_note(item_id), note)
                self.assertEqual(self.db.get_item_index_status(item_id), index)
                self.assertEqual(runner.stage2_calls, 1)
                submit.assert_not_called()

    def test_only_codex_queue_detaches_pending_batch_on_local_v3_recovery(self) -> None:
        self.service.stage_runner = FakeStageRunner()
        for backend, batch in [("openai_compatible", False), ("openai_compatible", True), ("codex_subagent", True)]:
            with self.subTest(backend=backend, batch=batch):
                self.service.settings = replace(self.settings, normalize_backend=backend)
                item_id = f"item_restore_{backend}_{batch}"
                item = self._create_item(item_id)
                manifest = self._write_pending_manifest(f"batch_{item_id}", [item])
                directory = item_paths(self.paths, item_id).normalized_dir
                canonical = {"schema_version": 3, "topic_cards": []}
                write_json(directory / "structured_note.json", canonical)
                write_json(directory / "raw_model_output.json", {"provider": "original", "model": "writer"})
                with patch.object(self.service, "_get_batch", return_value={"status": "in_progress"}):
                    result = self.service.normalize_items([item], use_batch=batch)
                self.assertEqual(result[0]["reason"], "existing_local_v3_note")
                self.assertEqual((result[0]["provider"], result[0]["model"]), ("original", "writer"))
                self.assertEqual(self.db.get_normalized_note(item_id)["note_json"], canonical)
                self.assertEqual(manifest.exists(), backend != "codex_subagent")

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
        self.assertEqual(request_payload["custom_id"], "item_batch_submit::stage2_merge")
        self.assertEqual(manifest["items"][0]["prompt_meta"]["text_passes"], 1)
        self.assertIn("sparse 内容", request_payload["body"]["messages"][0]["content"])
        note = self.db.get_normalized_note("item_batch_submit")
        self.assertEqual(note["status"], "submitted")

    def test_batch_submit_upload_failure_leaves_no_pending_state(self) -> None:
        item = self._long_research("item_batch_upload_failure")
        requests, _ = self.service._prepare_text(item, use_batch=True)

        with (
            patch.object(self.service, "_upload_batch_file", side_effect=RuntimeError("upload failed")),
            patch.object(self.service, "_create_batch") as create_mock,
            self.assertRaises(RuntimeError),
        ):
            self.service._submit_batch_requests(
                requests=requests,
                stage=STAGE1_TEXT,
                model=self.settings.llm_model,
            )

        create_mock.assert_not_called()
        self.assertEqual(list(self.service._batch_root().glob("*.json")), [])
        self.assertEqual(list(self.service._batch_root().glob("*.jsonl")), [])
        self.assertIsNone(self.db.get_normalized_note("item_batch_upload_failure"))
        self.assertEqual(self.db.list_normalize_stage_runs("item_batch_upload_failure"), [])

    def test_batch_submit_create_failure_leaves_no_pending_state(self) -> None:
        item = self._long_research("item_batch_create_failure")
        requests, _ = self.service._prepare_text(item, use_batch=True)

        with (
            patch.object(self.service, "_upload_batch_file", return_value="file_batch_input"),
            patch.object(self.service, "_create_batch", side_effect=RuntimeError("create failed")),
            self.assertRaises(RuntimeError),
        ):
            self.service._submit_batch_requests(
                requests=requests,
                stage=STAGE1_TEXT,
                model=self.settings.llm_model,
            )

        self.assertEqual(list(self.service._batch_root().glob("*.json")), [])
        self.assertEqual(list(self.service._batch_root().glob("*.jsonl")), [])
        self.assertIsNone(self.db.get_normalized_note("item_batch_create_failure"))
        self.assertEqual(self.db.list_normalize_stage_runs("item_batch_create_failure"), [])

    def test_completed_stage1_batch_writes_ready_chunk_manifest(self) -> None:
        item = self._long_research("item_stage1_completed")
        requests, _ = self.service._prepare_text(item, use_batch=True)
        manifest = {
            "schema_version": 3,
            "stage": STAGE1_TEXT,
            "batch_id": "batch_stage1_completed",
            "model": self.settings.llm_model,
            "items": requests,
        }
        output_text = json.dumps(
            {
                "custom_id": requests[0]["custom_id"],
                "response": {
                    "body": {
                        "choices": [{"message": {"content": "# Stage1 Chunk Note\n\n## Chunk Summary\n第一阶段完成。"}}],
                        "usage": {"total_tokens": 11},
                    }
                },
            },
            ensure_ascii=False,
        )

        results = self.service._process_completed_stage1_batch(manifest, [json.loads(output_text)], [])

        self.assertEqual(results[0]["status"], "stage_completed")
        self.assertEqual(results[0]["stage"], STAGE1_TEXT)
        state = self.service._stage1_state(item)
        self.assertTrue(state["ready"])
        stage1_manifest = json.loads((item_paths(self.paths, "item_stage1_completed").normalized_dir / "stage1_text" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(stage1_manifest["status"], "ready")
        self.assertIn("第一阶段完成", self.service._stage1_chunk_path("item_stage1_completed", 1).read_text(encoding="utf-8"))

    def test_completed_stage1_batch_marks_missing_output_failed(self) -> None:
        item = self._long_research("item_stage1_missing_output")
        requests, _ = self.service._prepare_text(item, use_batch=True)
        manifest = {
            "schema_version": 3,
            "stage": STAGE1_TEXT,
            "batch_id": "batch_stage1_missing_output",
            "model": self.settings.llm_model,
            "items": requests,
        }

        results = self.service._process_completed_stage1_batch(manifest, [], [])

        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["stage"], STAGE1_TEXT)
        self.assertIn("did not return output or error", results[0]["error"])
        self.assertFalse(self.service._stage1_state(item)["ready"])
        note = self.db.get_normalized_note("item_stage1_missing_output")
        self.assertEqual(note["status"], "failed")

    def test_batch_stage2_submits_only_after_stage1_ready_and_visual_skipped(self) -> None:
        item = self._long_research("item_stage2_ready")
        self._write_ready_stage1("item_stage2_ready", content="# Stage1 Chunk Note\n\n## Chunk Summary\n可用于第二阶段。\n")
        submit_calls: list[dict[str, object]] = []

        def fake_submit(*, requests: list[dict[str, object]], stage: str, model: str) -> tuple[str, Path]:
            submit_calls.append({"stage": stage, "model": model, "requests": requests})
            return f"batch_{stage}", self.service._batch_root() / f"batch_{stage}.json"

        with patch.object(self.service, "_submit_batch_requests", side_effect=fake_submit):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual([call["stage"] for call in submit_calls], [STAGE2_MERGE])
        self.assertEqual(submit_calls[0]["model"], self.settings.llm_model)
        request = submit_calls[0]["requests"][0]  # type: ignore[index]
        self.assertEqual(request["custom_id"], "item_stage2_ready::stage2_merge")
        self.assertIn("可用于第二阶段", request["prompt_text"])
        self.assertIn("无视频视觉补充。", request["prompt_text"])
        self.assertEqual(results[-1]["status"], "submitted")
        self.assertEqual(results[-1]["stage"], STAGE2_MERGE)

    def test_visual_state_preserves_empty_visual_terminal_status(self) -> None:
        item = self._create_item("item_empty_visual", source_type="bilibili_video")
        visual_dir = item_paths(self.paths, "item_empty_visual").extracted_dir / "visual"
        visual_dir.mkdir(parents=True, exist_ok=True)
        (visual_dir / "vision_notes.md").write_text("# Visual Evidence Notes\n\nNo useful visual evidence selected.\n", encoding="utf-8")
        write_json(visual_dir / "vision_notes.json", {"outputs": [], "status": "no_candidate_frames"})
        write_json(
            visual_dir / "visual_cost.json",
            {
                "status": "no_candidate_frames",
                "total": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            },
        )

        state = self.service._visual_state(item)

        self.assertTrue(state["ready"])
        self.assertEqual(state["status"], "no_candidate_frames")
        self.assertEqual(state["usage"], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})

    def test_batch_text_and_visual_stage1_submit_as_separate_models(self) -> None:
        item = self._create_item("item_video_parallel", source_type="tencent_meeting_recording")
        stage1_request = {
            "custom_id": "item_video_parallel::stage1_text::0001",
            "item_id": "item_video_parallel",
            "title": "测试条目",
            "chunk_index": 1,
            "chunk_count": 1,
            "prompt_text": "stage1 prompt",
            "prompt_meta": {},
            "input_hash": "stage1_hash",
            "output_path": item_paths(self.paths, "item_video_parallel").normalized_dir / "stage1_text" / "chunk_0001.md",
        }
        visual_request = {
            "custom_id": "item_video_parallel::visual_frame_select::0001",
            "item_id": "item_video_parallel",
            "title": "测试条目",
            "body": {"model": self.settings.visual_frame_selection_model, "messages": [{"role": "user", "content": "select"}]},
            "prompt_meta": {},
            "input_hash": "visual_hash",
            "output_path": item_paths(self.paths, "item_video_parallel").extracted_dir / "visual" / "frame_selection.json",
        }
        submit_calls: list[dict[str, object]] = []

        def fake_submit(*, requests: list[dict[str, object]], stage: str, model: str) -> tuple[str, Path]:
            submit_calls.append({"stage": stage, "model": model, "requests": requests})
            return f"batch_{stage}", self.service._batch_root() / f"batch_{stage}.json"

        with (
            patch.object(self.service, "_prepare_text", return_value=([stage1_request], None)),
            patch.object(
                self.service,
                "_visual_batch_state",
                return_value={"ready": False, "stage": VISUAL_SELECT_STAGE, "status": "needs_selection", "requests": [visual_request]},
            ),
            patch.object(self.service, "_submit_batch_requests", side_effect=fake_submit),
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual([call["stage"] for call in submit_calls], [STAGE1_TEXT, VISUAL_SELECT_STAGE])
        self.assertEqual(submit_calls[0]["model"], self.settings.llm_model)
        self.assertEqual(submit_calls[1]["model"], self.settings.visual_frame_selection_model)
        self.assertNotEqual(submit_calls[0]["model"], submit_calls[1]["model"])
        self.assertEqual([row["stage"] for row in results if row.get("status") == "submitted"], [STAGE1_TEXT, VISUAL_SELECT_STAGE])

    def test_batch_visual_recognize_waits_and_does_not_submit_stage2(self) -> None:
        item = self._long_research("item_video_recognize", source_type="tencent_meeting_recording")
        self._write_ready_stage1("item_video_recognize")
        recognize_request = {
            "custom_id": "item_video_recognize::visual_frame_recognize::0001",
            "item_id": "item_video_recognize",
            "title": "测试条目",
            "body": {"model": self.settings.visual_vision_model, "messages": [{"role": "user", "content": "recognize"}]},
            "prompt_meta": {},
            "input_hash": "recognize_hash",
            "output_path": item_paths(self.paths, "item_video_recognize").extracted_dir / "visual" / "vision_outputs.json",
        }
        submit_calls: list[dict[str, object]] = []

        def fake_submit(*, requests: list[dict[str, object]], stage: str, model: str) -> tuple[str, Path]:
            submit_calls.append({"stage": stage, "model": model, "requests": requests})
            return f"batch_{stage}", self.service._batch_root() / f"batch_{stage}.json"

        with (
            patch.object(
                self.service,
                "_visual_batch_state",
                return_value={"ready": False, "stage": VISUAL_RECOGNIZE_STAGE, "status": "needs_recognition", "requests": [recognize_request]},
            ),
            patch.object(self.service, "_submit_batch_requests", side_effect=fake_submit),
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual([call["stage"] for call in submit_calls], [VISUAL_RECOGNIZE_STAGE])
        self.assertEqual(submit_calls[0]["model"], self.settings.visual_vision_model)
        self.assertNotIn(STAGE2_MERGE, [row.get("stage") for row in results])

    def test_pending_visual_batch_is_not_resubmitted(self) -> None:
        item = self._long_research("item_pending_visual", source_type="tencent_meeting_recording")
        self._write_pending_manifest("batch_pending_visual", [item], stage=VISUAL_SELECT_STAGE)
        batch_payload = {"id": "batch_pending_visual", "status": "in_progress", "request_counts": {"total": 1}}
        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(
                self.service,
                "_submit_batch_requests",
                return_value=("batch_stage1", self.service._batch_root() / "batch_stage1.json"),
            ) as submit_mock,
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual(results[0]["status"], "submitted")
        self.assertEqual(results[0]["stage"], VISUAL_SELECT_STAGE)
        self.assertEqual(results[0]["reason"], "pending_batch")
        submit_mock.assert_called_once()
        self.assertEqual(submit_mock.call_args.kwargs["stage"], STAGE1_TEXT)
        submitted_stages = [row.get("stage") for row in results if row.get("status") == "submitted"]
        self.assertEqual(submitted_stages, [VISUAL_SELECT_STAGE, STAGE1_TEXT])
        self.assertNotIn("blocked", [row.get("status") for row in results])

    def test_pending_stage1_does_not_block_visual_submission(self) -> None:
        item = self._create_item("item_pending_stage1", source_type="tencent_meeting_recording")
        self._write_pending_manifest("batch_pending_stage1", [item], stage=STAGE1_TEXT)
        visual_request = {
            "custom_id": "item_pending_stage1::visual_select::0001",
            "item_id": "item_pending_stage1",
            "title": "测试条目",
            "body": {"model": self.settings.visual_frame_selection_model, "messages": [{"role": "user", "content": "select"}]},
            "prompt_meta": {},
            "input_hash": "visual_hash",
            "output_path": item_paths(self.paths, "item_pending_stage1").extracted_dir / "visual" / "frame_selection.json",
        }
        submit_calls: list[dict[str, object]] = []

        def fake_submit(*, requests: list[dict[str, object]], stage: str, model: str) -> tuple[str, Path]:
            submit_calls.append({"stage": stage, "model": model, "requests": requests})
            return f"batch_{stage}", self.service._batch_root() / f"batch_{stage}.json"

        with (
            patch.object(self.service, "_get_batch", return_value={"id": "batch_pending_stage1", "status": "in_progress"}),
            patch.object(
                self.service,
                "_visual_batch_state",
                return_value={"ready": False, "stage": VISUAL_SELECT_STAGE, "status": "needs_selection", "requests": [visual_request]},
            ),
            patch.object(self.service, "_submit_batch_requests", side_effect=fake_submit),
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual([call["stage"] for call in submit_calls], [VISUAL_SELECT_STAGE])
        submitted_stages = [row.get("stage") for row in results if row.get("status") == "submitted"]
        self.assertEqual(submitted_stages, [STAGE1_TEXT, VISUAL_SELECT_STAGE])

    def test_stage1_error_does_not_create_ready_state_or_stage2(self) -> None:
        item = self._long_research("item_stage1_error")
        requests, _ = self.service._prepare_text(item, use_batch=True)
        manifest = {
            "schema_version": 3,
            "stage": STAGE1_TEXT,
            "batch_id": "batch_stage1_error",
            "model": self.settings.llm_model,
            "items": requests,
        }
        error_text = json.dumps(
            {"custom_id": requests[0]["custom_id"], "error": {"message": "quota exceeded"}},
            ensure_ascii=False,
        )

        results = self.service._process_completed_stage1_batch(manifest, [], [json.loads(error_text)])

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["stage"], STAGE1_TEXT)
        self.assertFalse(self.service._stage1_state(item)["ready"])
        self.assertFalse(self.service._stage1_chunk_path("item_stage1_error", 1).exists())

        submit_calls: list[dict[str, object]] = []

        def fake_submit(*, requests: list[dict[str, object]], stage: str, model: str) -> tuple[str, Path]:
            submit_calls.append({"stage": stage, "model": model, "requests": requests})
            return f"batch_{stage}", self.service._batch_root() / f"batch_{stage}.json"

        with patch.object(self.service, "_submit_batch_requests", side_effect=fake_submit):
            self.service.normalize_items([item], use_batch=True)
        self.assertEqual([call["stage"] for call in submit_calls], [STAGE1_TEXT])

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

    def test_completed_stage2_batch_marks_missing_output_failed(self) -> None:
        item_done = self._create_item("item_stage2_done")
        item_missing = self._create_item("item_stage2_missing")
        manifest_path = self._write_pending_manifest("batch_stage2_partial", [item_done, item_missing])
        batch_payload = {"id": "batch_stage2_partial", "status": "completed", "output_file_id": "file_output_1", "error_file_id": None}
        output_text = json.dumps(
            {
                "custom_id": f"{item_done['item_id']}::{STAGE2_MERGE}",
                "response": {"body": {"choices": [{"message": {"content": MODEL_MARKDOWN}}]}},
            },
            ensure_ascii=False,
        )

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_download_file_text", return_value=output_text),
        ):
            results = self.service._collect_batch_updates()

        by_item = {row["item_id"]: row for row in results}
        self.assertEqual(by_item["item_stage2_done"]["status"], "normalized")
        self.assertEqual(by_item["item_stage2_missing"]["status"], "failed")
        self.assertIn("did not return output or error", by_item["item_stage2_missing"]["error"])
        self.assertEqual(self.db.get_normalized_note("item_stage2_missing")["status"], "failed")
        self.assertFalse(manifest_path.exists())

    def test_completed_visual_select_batch_marks_missing_output_failed(self) -> None:
        item_done = self._create_item("item_visual_done", source_type="tencent_meeting_recording")
        item_missing = self._create_item("item_visual_missing", source_type="tencent_meeting_recording")
        manifest = {
            "schema_version": 3,
            "stage": VISUAL_SELECT_STAGE,
            "batch_id": "batch_visual_select_partial",
            "model": self.settings.visual_frame_selection_model,
            "items": [
                {
                    "custom_id": f"{item_done['item_id']}::{VISUAL_SELECT_STAGE}::0001",
                    "item_id": str(item_done["item_id"]),
                    "input_hash": "done_hash",
                    "output_path": str(item_paths(self.paths, str(item_done["item_id"])).extracted_dir / "visual" / "frame_selection_shards" / "shard_0001.json"),
                    "prompt_meta": {},
                },
                {
                    "custom_id": f"{item_missing['item_id']}::{VISUAL_SELECT_STAGE}::0001",
                    "item_id": str(item_missing["item_id"]),
                    "input_hash": "missing_hash",
                    "output_path": str(item_paths(self.paths, str(item_missing["item_id"])).extracted_dir / "visual" / "frame_selection_shards" / "shard_0001.json"),
                    "prompt_meta": {},
                },
            ],
        }
        output_text = json.dumps(
            {
                "custom_id": f"{item_done['item_id']}::{VISUAL_SELECT_STAGE}::0001",
                "response": {"body": {"choices": [{"message": {"content": json.dumps({"selected": []})}}]}},
            },
            ensure_ascii=False,
        )

        results = self.service._process_completed_visual_select_batch(manifest, [json.loads(output_text)], [])

        by_item = {row["item_id"]: row for row in results}
        self.assertEqual(by_item["item_visual_done"]["status"], "stage_completed")
        self.assertEqual(by_item["item_visual_missing"]["status"], "failed")
        self.assertIn("did not return output or error", by_item["item_visual_missing"]["error"])
        self.assertEqual(self.db.get_normalized_note("item_visual_missing")["status"], "failed")

    def test_visual_recognize_batch_error_skips_frame_without_failing_item(self) -> None:
        item = self._create_item("item_visual_recognize_error", source_type="tencent_meeting_recording")
        item_id = str(item["item_id"])
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        output_path = visual_dir / "vision_outputs" / "frame_0001.json"
        write_json(
            visual_dir / "vision_recognition_manifest.json",
            {
                "stage": VISUAL_RECOGNIZE_STAGE,
                "item_id": item_id,
                "outputs": [
                    {
                        "ordinal": 1,
                        "output_path": str(output_path),
                        "frame": {"timestamp": "00:00:10", "path": "data/items/item_visual_recognize_error/frame.jpg"},
                    }
                ],
            },
        )
        manifest = {
            "schema_version": 3,
            "stage": VISUAL_RECOGNIZE_STAGE,
            "batch_id": "batch_visual_recognize_error",
            "model": self.settings.visual_vision_model,
            "items": [
                {
                    "custom_id": f"{item_id}::{VISUAL_RECOGNIZE_STAGE}::0001",
                    "item_id": item_id,
                    "input_hash": "recognize_hash",
                    "output_path": str(output_path),
                    "prompt_meta": {"ordinal": 1},
                }
            ],
        }
        error_text = json.dumps(
            {
                "custom_id": f"{item_id}::{VISUAL_RECOGNIZE_STAGE}::0001",
                "error": {"code": "data_inspection_failed", "message": "blocked"},
            },
            ensure_ascii=False,
        )

        results = self.service._process_completed_visual_recognize_batch(manifest, [], [json.loads(error_text)])

        self.assertEqual(results[0]["status"], "stage_skipped")
        payload = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["skipped"])
        self.assertEqual(payload["error"]["code"], "data_inspection_failed")
        self.assertTrue((visual_dir / "vision_notes.md").exists())
        self.assertIsNone(self.db.get_normalized_note(item_id))
        stage = self.db.conn.execute(
            """
            select * from normalize_stage_runs
            where item_id = ? and stage = ? and input_hash = ?
            """,
            (item_id, VISUAL_RECOGNIZE_STAGE, "recognize_hash"),
        ).fetchone()
        self.assertIsNotNone(stage)
        self.assertEqual(stage["status"], "skipped")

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

    def test_collect_keeps_transitional_batch_statuses_pending(self) -> None:
        statuses = ["queued", "running", "cancelling"]
        manifests = {}
        for status in statuses:
            item = self._create_item(f"item_pending_{status}")
            manifests[status] = self._write_pending_manifest(f"batch_pending_{status}", [item])

        def fake_get_batch(batch_id: str) -> dict[str, object]:
            status = batch_id.removeprefix("batch_pending_")
            return {"id": batch_id, "status": status, "request_counts": {"total": 1}}

        with patch.object(self.service, "_get_batch", side_effect=fake_get_batch):
            results = self.service._collect_batch_updates()

        self.assertEqual(results, [])
        for status, manifest_path in manifests.items():
            self.assertTrue(manifest_path.exists())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], status)

    def test_quota_collection_errors_allow_other_batches_and_new_targets_to_progress(self) -> None:
        get_item = self._create_item("item_unavailable_batch")
        download_item = self._create_item("item_unavailable_file")
        completed_item = self._create_item("item_available_batch")
        new_item = self._create_item("item_new_batch")
        get_path = self._write_pending_manifest("a_get", [get_item])
        download_path = self._write_pending_manifest("b_download", [download_item])
        completed_path = self._write_pending_manifest("c_completed", [completed_item])

        def get_batch(batch_id: str) -> dict[str, object]:
            if batch_id == "a_get":
                raise RuntimeError("provider timeout")
            return {
                "status": "completed",
                "output_file_id": batch_id,
                "error_file_id": "unavailable-errors" if batch_id == "b_download" else None,
            }

        def download_file(file_id: str) -> str:
            if file_id == "unavailable-errors":
                raise RuntimeError("error file unavailable")
            item = download_item if file_id == "b_download" else completed_item
            return json.dumps(
                {
                    "custom_id": f"{item['item_id']}::{STAGE2_MERGE}",
                    "response": {"body": {"choices": [{"message": {"content": MODEL_MARKDOWN}}]}},
                }
            )

        with (
            patch.object(self.service, "_get_batch", side_effect=get_batch),
            patch.object(self.service, "_download_file_text", side_effect=download_file),
            patch.object(self.service, "_upload_batch_file", return_value="new-file"),
            patch.object(self.service, "_create_batch", return_value={"id": "new-batch", "status": "queued"}),
        ):
            results = self.service.normalize_items([new_item], use_batch=True)

        failures = {row["batch_id"]: row for row in results if row["status"] == "failed"}
        self.assertEqual(set(failures), {"a_get", "b_download"})
        self.assertIn("provider timeout", failures["a_get"]["error"])
        self.assertIn("error file unavailable", failures["b_download"]["error"])
        self.assertTrue(all(row["retryable"] for row in failures.values()))
        self.assertTrue(get_path.exists())
        self.assertTrue(download_path.exists())
        self.assertFalse(completed_path.exists())
        self.assertEqual(self.db.get_normalized_note(str(download_item["item_id"]))["status"], "submitted")
        self.assertEqual(self.db.get_normalized_note(str(completed_item["item_id"]))["status"], "succeeded")
        self.assertTrue(any(row.get("batch_id") == "new-batch" for row in results))

        with (
            patch.object(self.service, "_get_batch", side_effect=RuntimeError("provider timeout")),
            patch.object(self.service, "_chat_completion") as completion,
        ):
            results = self.service.normalize_items([get_item])
        completion.assert_not_called()
        self.assertTrue(get_path.exists())
        self.assertTrue(any(row.get("batch_id") == "a_get" and row.get("retryable") for row in results))

    def test_quota_damaged_manifests_do_not_interfere_with_valid_batches(self) -> None:
        existing = self._create_item("item_healthy_manifest")
        new_item = self._create_item("item_new_with_damaged_manifest")
        pending = self._write_pending_manifest("healthy", [existing])
        damaged = {
            "a_invalid_json.json": b"{broken",
            "b_invalid_shape.json": b'{"batch_id": "damaged", "items": ["invalid entry"]}',
        }
        for name, content in damaged.items():
            (self.service._batch_root() / name).write_bytes(content)

        with (
            patch.object(self.service, "_get_batch", return_value={"status": "queued"}) as get_batch,
            patch.object(self.service, "_upload_batch_file", return_value="new-file"),
            patch.object(self.service, "_create_batch", return_value={"id": "new-batch", "status": "queued"}),
        ):
            results = self.service.normalize_items([new_item], use_batch=True)

        get_batch.assert_called_once_with("healthy")
        self.assertTrue(pending.exists())
        failures = [row for row in results if row["status"] == "failed"]
        self.assertEqual({Path(row["manifest_path"]).name for row in failures}, set(damaged))
        self.assertTrue(all(row["reason"] == "invalid_batch_manifest" for row in failures))
        self.assertEqual(results[-1]["batch_id"], "new-batch")
        for name, content in damaged.items():
            self.assertEqual((self.service._batch_root() / name).read_bytes(), content)

    def test_sync_bulk_does_not_lock_items_waiting_for_their_turn(self) -> None:
        first = self._create_item("item_first_long_video")
        second = self._create_item("item_later_video")
        def normalize(item):
            if item is first:
                with self.service.batch_store.item_lock(second["item_id"]) as acquired:
                    self.assertTrue(acquired, "the waiting item should be available to another process")
            return {"provider": "offline", "model_name": "offline"}
        with patch.object(self.service, "_normalize_item_sync", side_effect=normalize):
            rows = self.service.normalize_items([first, second])
        self.assertEqual([row["status"] for row in rows], ["normalized", "normalized"])

    def test_completed_batch_processing_error_is_isolated_from_new_item(self) -> None:
        previous = self._create_item("item_bad_visual_response")
        fresh = self._create_item("item_independent_text")
        pending = self._write_pending_manifest("bad-results", [previous], stage=VISUAL_SELECT_STAGE)
        with (
            patch.object(self.service, "_get_batch", return_value={"status": "completed"}),
            patch.object(self.service, "_process_completed_batch", side_effect=ValueError("invalid visual response")),
            patch.object(self.service, "_upload_batch_file", return_value="input"),
            patch.object(self.service, "_create_batch", return_value={"id": "independent", "status": "queued"}),
        ):
            rows = self.service.normalize_items([fresh], use_batch=True)
        self.assertTrue(pending.exists())
        self.assertTrue(any(row.get("batch_id") == "bad-results" and row.get("retryable") for row in rows))
        self.assertTrue(any(row.get("batch_id") == "independent" and row["status"] == "submitted" for row in rows))

    def test_quota_codex_with_unconfigured_remote_batches_normalizes_other_items(self) -> None:
        video = self._create_item("item_remote_config_video", source_type="tencent_meeting_recording")
        local_item = self._create_item("item_codex_with_old_remote_batch")
        pending = self._write_pending_manifest("old-visual-batch", [video], stage=VISUAL_SELECT_STAGE)
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent", llm_base_url="", llm_api_key=""),
            db=self.db,
        )
        service.stage_runner = FakeStageRunner()
        with patch.object(service, "_get_batch") as get_batch:
            results = service.normalize_items([video, local_item], use_batch=True)

        get_batch.assert_not_called()
        self.assertTrue(pending.exists())
        error = next(row for row in results if row["item_id"] == video["item_id"] and row["status"] == "failed")
        self.assertTrue(error["retryable"])
        self.assertIn("KB_LLM_BASE_URL", error["error"])
        self.assertEqual(results[-1]["item_id"], local_item["item_id"])
        self.assertEqual(results[-1]["status"], "normalized")

    def test_quota_codex_missing_visual_configuration_fails_only_the_video_item(self) -> None:
        video = self._create_item("item_new_video_missing_config", source_type="tencent_meeting_recording")
        text = self._create_item("item_codex_with_new_video")
        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, normalize_backend="codex_subagent", llm_base_url="", llm_api_key="", codex_workers=1),
            db=self.db,
        )
        service.stage_runner = FakeStageRunner()

        def visual_state(item: dict[str, object]) -> dict[str, object]:
            if item["item_id"] == video["item_id"]:
                return {"ready": False, "stage": VISUAL_SELECT_STAGE, "requests": [{"item_id": video["item_id"]}]}
            return {"ready": True, "status": "skipped_no_video", "content": "", "path": None}

        with (
            patch.object(service, "_visual_batch_state", side_effect=visual_state),
            patch.object(service, "_submit_batch_requests", side_effect=RuntimeError("remote unavailable")) as submit,
        ):
            results = service.normalize_items([video, text], use_batch=True)

        submit.assert_not_called()
        by_item = {row["item_id"]: row for row in results}
        self.assertIn("KB_LLM_BASE_URL", by_item[video["item_id"]]["error"])
        self.assertEqual(by_item[video["item_id"]]["status"], "failed")
        self.assertEqual(by_item[text["item_id"]]["status"], "normalized")

    def test_quota_legacy_stage1_is_recomputed_once_without_verified_provenance(self) -> None:
        item = self._long_research("item_legacy_stage1")
        with patch.object(
            self.service, "_chat_completion", return_value={"choices": [{"message": {"content": "old paid content"}}]}
        ):
            self.service._prepare_text_sync(item)

        run, = self.db.list_normalize_stage_runs(str(item["item_id"]))
        metadata = dict(run["metadata_json"])
        metadata.pop("stage1_cache_key")
        metadata.pop("stage1_content_sha256")
        self.db.upsert_normalize_stage_run({**run, "metadata_json": metadata})

        service = NormalizationService(
            root=self.root,
            paths=self.paths,
            settings=replace(self.settings, llm_base_url="https://new-provider.invalid/v1"),
            db=self.db,
        )
        with patch.object(
            service, "_chat_completion", return_value={"choices": [{"message": {"content": "new verified content"}}]}
        ) as completion:
            notes = service._prepare_text_sync(item)
            retried_notes = service._prepare_text_sync(item)

        self.assertEqual(notes[0]["content"].strip(), "new verified content")
        self.assertEqual(retried_notes, notes)
        completion.assert_called_once()

    def test_quota_sync_leaves_batch_created_after_collection_pending(self) -> None:
        item = self._create_item("item_batch_created_concurrently")
        collect = self.service._collect_batch_updates

        def collect_before_other_process_submits(*args: object, **kwargs: object) -> list[dict[str, object]]:
            results = collect(*args, **kwargs)
            self._write_pending_manifest("batch_created_concurrently", [item])
            return results

        with (
            patch.object(self.service, "_collect_batch_updates", side_effect=collect_before_other_process_submits),
            patch.object(self.service, "_chat_completion", return_value={"choices": [{"message": {"content": MODEL_MARKDOWN}}]}) as completion,
        ):
            results = self.service.normalize_items([item])

        completion.assert_not_called()
        self.assertEqual(results[-1]["reason"], "pending_batch")
        self.assertTrue((self.service._batch_root() / "batch_created_concurrently.json").exists())

    def test_quota_sync_retry_reuses_stage1_after_stage2_failure(self) -> None:
        item = self._long_research("item_sync_stage2_retry")
        stage1 = {"choices": [{"message": {"content": "# Stage1 Chunk Note\n\n用于重试的内容。"}}]}
        stage2 = {"choices": [{"message": {"content": MODEL_MARKDOWN}}]}
        with patch.object(
            self.service, "_chat_completion", side_effect=[stage1, RuntimeError("merge unavailable"), stage2]
        ) as completion:
            first_attempt = self.service.normalize_items([item])
            second_attempt = self.service.normalize_items([item])

        self.assertEqual(first_attempt[-1]["status"], "failed")
        self.assertEqual(second_attempt[-1]["status"], "normalized")
        self.assertEqual(completion.call_count, 3)
        self.assertIn("用于重试的内容", completion.call_args.args[0])

    def test_quota_stage1_cache_requires_matching_prompt_execution_and_artifact(self) -> None:
        for change in ("input", "prompt", "model", "endpoint", "backend", "artifact"):
            with self.subTest(change=change):
                item_id = f"item_stage1_cache_{change}"
                item = self._long_research(item_id)
                settings = self.settings
                cached = "# Stage1 Chunk Note: paid content"
                fresh = "# Stage1 Chunk Note: fresh content"
                with patch.object(
                    self.service, "_chat_completion", return_value={"choices": [{"message": {"content": cached}}]}
                ) as completion:
                    self.service._prepare_text_sync(item)
                    self.assertEqual(self.service._prepare_text_sync(item)[0]["content"].strip(), cached)
                self.assertEqual(completion.call_count, 1)

                if change == "input":
                    self.service._normalize_input_path(item_id).write_text("changed source material" + "研" * 40_001, encoding="utf-8")
                elif change == "prompt":
                    item = {**item, "title": "新的提示词上下文"}
                elif change == "model":
                    settings = replace(settings, llm_model="new-model")
                elif change == "endpoint":
                    settings = replace(settings, llm_base_url="https://other.invalid/v1")
                elif change == "backend":
                    settings = replace(settings, normalize_backend="codex_subagent", codex_model="gpt-5.5")
                elif change == "artifact":
                    self.service._stage1_chunk_path(item_id, 1).write_bytes(b"damaged")

                service = NormalizationService(root=self.root, paths=self.paths, settings=settings, db=self.db)
                if change == "backend":
                    service.stage_runner = FakeStageRunner()
                    notes = service._prepare_text_sync(item)
                    self.assertEqual(service.stage_runner.stage1_calls, 1)
                    self.assertNotIn(cached, notes[0]["content"])
                else:
                    with patch.object(
                        service, "_chat_completion", return_value={"choices": [{"message": {"content": fresh}}]}
                    ) as next_completion:
                        notes = service._prepare_text_sync(item)
                    next_completion.assert_called_once()
                    self.assertEqual(notes[0]["content"].strip(), fresh)

    def test_quota_batch_retry_submits_only_failed_stage1_chunks(self) -> None:
        item_id = "item_batch_chunk_retry"
        item = self._create_item(item_id)
        self.service._normalize_input_path(item_id).write_text("文" * 48_001, encoding="utf-8")
        submitted_payloads = []

        def upload(request_file: Path) -> str:
            submitted_payloads.append([json.loads(line) for line in request_file.read_text(encoding="utf-8").splitlines()])
            return f"file-{len(submitted_payloads)}"

        def create(file_id: str) -> dict[str, object]:
            return {"id": f"batch-{file_id}", "status": "queued"}

        def get_batch(batch_id: str) -> dict[str, object]:
            return {
                "id": batch_id,
                "status": "completed",
                "output_file_id": batch_id,
                "error_file_id": "errors" if batch_id == "batch-file-1" else None,
            }

        def output_payload(index: int, content: str) -> str:
            return json.dumps(
                {
                    "custom_id": f"{item_id}::{STAGE1_TEXT}::{index:04d}",
                    "response": {"body": {"choices": [{"message": {"content": f"# Stage1 Chunk Note: {content}"}}]}},
                }
            )

        outputs = {
            "batch-file-1": output_payload(1, "First paid chunk."),
            "batch-file-2": output_payload(2, "Second paid chunk."),
            "errors": json.dumps({"custom_id": f"{item_id}::{STAGE1_TEXT}::0002", "error": {"message": "quota exceeded"}}),
        }
        with (
            patch.object(self.service, "_upload_batch_file", side_effect=upload),
            patch.object(self.service, "_create_batch", side_effect=create),
            patch.object(self.service, "_get_batch", side_effect=get_batch),
            patch.object(self.service, "_download_file_text", side_effect=outputs.__getitem__),
        ):
            self.service.normalize_items([item], use_batch=True)
            retry_result = self.service.normalize_items([item], use_batch=True)
            merge_result = self.service.normalize_items([item], use_batch=True)

        self.assertEqual(
            [[row["custom_id"] for row in batch] for batch in submitted_payloads],
            [
                [f"{item_id}::{STAGE1_TEXT}::0001", f"{item_id}::{STAGE1_TEXT}::0002"],
                [f"{item_id}::{STAGE1_TEXT}::0002"],
                [f"{item_id}::{STAGE2_MERGE}"],
            ],
        )
        merge_prompt = submitted_payloads[-1][0]["body"]["messages"][0]["content"]
        self.assertIn("First paid chunk.", merge_prompt)
        self.assertIn("Second paid chunk.", merge_prompt)
        self.assertTrue(any(row["status"] == "failed" for row in retry_result))
        self.assertEqual(merge_result[-1]["stage"], STAGE2_MERGE)

    def test_quota_independent_processes_do_not_duplicate_batch_or_sync_calls(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        for use_batch in (False, True):
            with self.subTest(use_batch=use_batch):
                item = self._create_item(f"item_concurrent_{use_batch}")
                first_provider_call, second_provider_call, release = (ctx.Event() for _ in range(3))
                results = ctx.Queue()
                first_process = ctx.Process(
                    target=_normalize_in_process,
                    args=(self.root, self.settings, item),
                    kwargs={
                        "use_batch": use_batch,
                        "batch_id": "first",
                        "provider_called": first_provider_call,
                        "release": release,
                        "results": results,
                    },
                )
                second_process = ctx.Process(
                    target=_normalize_in_process,
                    args=(self.root, self.settings, item),
                    kwargs={
                        "use_batch": use_batch,
                        "batch_id": "second",
                        "provider_called": second_provider_call,
                        "release": None,
                        "results": results,
                    },
                )
                first_process.start()
                try:
                    self.assertTrue(first_provider_call.wait(timeout=10))
                    second_process.start()
                    second_process.join(timeout=10)
                    self.assertFalse(second_process.is_alive())
                    self.assertFalse(second_provider_call.is_set())
                finally:
                    release.set()
                    for process in (first_process, second_process):
                        if process.pid is not None:
                            process.join(timeout=10)
                            if process.is_alive():
                                process.kill()
                                process.join()

                self.assertEqual(first_process.exitcode, 0)
                self.assertEqual(second_process.exitcode, 0)
                rows = dict([results.get(timeout=2), results.get(timeout=2)])
                self.assertEqual(rows["first"][-1]["status"], "submitted" if use_batch else "normalized")
                self.assertEqual(rows["second"][-1]["reason"], "normalize_in_progress")
                self.assertEqual(len(self.service.batch_store.pending_manifest_paths()), int(use_batch))
                results.close()

    def test_quota_collect_lock_allows_an_independent_item_to_submit(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        collecting_item = self._create_item("item_concurrent_collect")
        new_item = self._create_item("item_concurrent_unrelated")
        manifest_path = self._write_pending_manifest("batch_collect", [collecting_item])
        download_started, release = ctx.Event(), ctx.Event()
        results = ctx.Queue()
        process = ctx.Process(
            target=_collect_in_process,
            args=(self.root, self.settings, str(collecting_item["item_id"]), download_started, release, results),
        )
        process.start()
        try:
            self.assertTrue(download_started.wait(timeout=10))
            with (
                patch.object(self.service, "_get_batch") as get_batch,
                patch.object(self.service, "_upload_batch_file", return_value="new-file"),
                patch.object(self.service, "_create_batch", return_value={"id": "new-batch", "status": "queued"}),
            ):
                normalize_results = self.service.normalize_items([collecting_item, new_item], use_batch=True)
            get_batch.assert_not_called()
            self.assertEqual(
                [(row["item_id"], row["status"]) for row in normalize_results],
                [(collecting_item["item_id"], "blocked"), (new_item["item_id"], "submitted")],
            )
        finally:
            release.set()
            process.join(timeout=10)
            if process.is_alive():
                process.kill()
                process.join()

        self.assertEqual(process.exitcode, 0)
        self.assertEqual(results.get(timeout=2)[0]["status"], "normalized")
        self.assertFalse(manifest_path.exists())
        self.assertEqual(self.db.get_normalized_note(str(collecting_item["item_id"]))["status"], "succeeded")
        results.close()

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

    def test_delete_note_removes_outputs_and_its_own_pending_work_before_rerun(self) -> None:
        item_id = "item_delete_note"
        item = self._long_research(item_id)
        self.service.stage_runner = FakeStageRunner()
        self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")
        paths = item_paths(self.paths, item_id)
        self.assertTrue(self.service._stage1_manifest_path(item_id).exists())
        self._write_pending_manifest("batch_shared", [item, self._create_item("other")])
        result = self.service.delete_notes([item_id, item_id])
        self.assertEqual(result["count"], 1)
        self.assertFalse((paths.normalized_dir / "model_note.md").exists())
        self.assertFalse((paths.normalized_dir / "structured_note.json").exists())
        self.assertFalse((paths.normalized_dir / "raw_model_output.json").exists())
        self.assertFalse(self.service._stage1_manifest_path(item_id).parent.exists())
        self.assertEqual(self.db.list_normalize_stage_runs(item_id), [])
        self.assertIsNone(self.db.get_normalized_note(item_id))
        self.assertEqual(set(self.service.batch_store.pending_item_stages()), {"other"})
        with patch.object(self.service, "_get_batch", return_value={"status": "in_progress"}):
            self.assertEqual(self.service.normalize_items([item])[0]["status"], "normalized")


if __name__ == "__main__":
    unittest.main()
