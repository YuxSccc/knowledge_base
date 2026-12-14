from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.answer import AnswerService, answer_system_prompt
from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database


class AnswerServiceTests(unittest.TestCase):
    def _settings(self, root: Path) -> Settings:
        return replace(
            Settings.from_env(root),
            llm_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            llm_api_key="test-key",
            answer_model="answer-test",
            answer_temperature=0.1,
            answer_max_items=1,
            answer_max_cards_per_item=1,
        )

    def test_answer_prompt_requires_grounded_citations(self) -> None:
        prompt = answer_system_prompt()
        self.assertIn("只使用 evidence pack", prompt)
        self.assertIn("[E1]", prompt)
        self.assertIn("弱相关证据", prompt)
        self.assertIn("item.organizations", prompt)
        self.assertIn("不要原样作为正文标题", prompt)
        self.assertIn("不要使用 Markdown 表格", prompt)

    def test_answer_uses_grouped_hits_as_evidence_pack(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = self._settings(root)
                retrieval_artifact = {
                    "schema": {"mode": "topic_summary"},
                    "answerability": {"status": "ok", "reasons": []},
                    "grouped_hits": [
                        {
                            "item_id": "item_1",
                            "title": "标题",
                            "creator": "作者",
                            "organizations": ["研究机构"],
                            "published_at": "2026-03-30T00:00:00+08:00",
                            "source_url": "https://example.test",
                            "cards": [
                                {
                                    "card_index": 1,
                                    "topic": "大豆",
                                    "summary": "大豆价格处于低位。",
                                    "details": ["等待均值回归。"],
                                    "score": 0.9,
                                    "candidate_sources": ["bm25", "vector"],
                                    "matched_terms": ["大豆"],
                                    "metadata": {
                                        "types": ["viewpoint"],
                                        "canonical_terms": ["大豆"],
                                        "surface_terms": ["美豆"],
                                    },
                                },
                                {
                                    "card_index": 2,
                                    "topic": "不应进入 evidence",
                                    "summary": "extra",
                                },
                            ],
                        }
                    ],
                }
                response = Mock()
                response.raise_for_status.return_value = None
                response.json.return_value = {
                    "choices": [{"message": {"content": "回答 [E1]"}}],
                    "usage": {"total_tokens": 10},
                }
                with (
                    patch("personal_kb.answer.ElasticsearchRetrievalService.retrieve", return_value=retrieval_artifact),
                    patch("personal_kb.answer.httpx.post", return_value=response) as post,
                ):
                    result = AnswerService(root=root, paths=paths, settings=settings, db=db).answer("之亦怎么看大豆")
            finally:
                db.close()

        self.assertEqual(result["answer_markdown"], "回答 [E1]")
        self.assertEqual(result["citations"][0]["id"], "E1")
        self.assertEqual(result["citations"][0]["topic"], "大豆")
        self.assertEqual(result["citations"][0]["summary"], "大豆价格处于低位。")
        self.assertEqual(result["citations"][0]["organizations"], ["研究机构"])
        request_payload = post.call_args.kwargs["json"]
        user_payload = json.loads(request_payload["messages"][1]["content"])
        self.assertEqual(len(user_payload["evidence"]), 1)
        self.assertTrue(any("不要使用 Markdown 表格" in row for row in user_payload["instructions"]["format"]))
        self.assertEqual(user_payload["instructions"]["citation_style"], "每条实质性判断后使用 [E1] 形式引用。")
        self.assertEqual(user_payload["evidence"][0]["item"]["organizations"], ["研究机构"])
        self.assertEqual(user_payload["evidence"][0]["card"]["summary"], "大豆价格处于低位。")
        self.assertNotIn("不应进入 evidence", request_payload["messages"][1]["content"])

    def test_answer_allows_more_cards_for_item_summary_questions(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = self._settings(root)
                cards = [
                    {
                        "card_index": index,
                        "topic": f"主题{index}",
                        "summary": f"摘要{index}",
                        "score": 1.0 - index / 100,
                        "candidate_sources": ["rerank"],
                        "metadata": {"types": [], "canonical_terms": [], "surface_terms": []},
                    }
                    for index in range(1, 8)
                ]
                retrieval_artifact = {
                    "schema": {"mode": "item_summary", "limit_items": 1},
                    "answerability": {"status": "ok", "reasons": []},
                    "grouped_hits": [
                        {
                            "item_id": "item_1",
                            "title": "周报",
                            "creator": "作者",
                            "organizations": [],
                            "published_at": "2026-03-30T00:00:00+08:00",
                            "source_url": "",
                            "cards": cards,
                        }
                    ],
                }
                response = Mock()
                response.raise_for_status.return_value = None
                response.json.return_value = {"choices": [{"message": {"content": "回答"}}]}
                with (
                    patch("personal_kb.answer.ElasticsearchRetrievalService.retrieve", return_value=retrieval_artifact),
                    patch("personal_kb.answer.httpx.post", return_value=response) as post,
                ):
                    result = AnswerService(root=root, paths=paths, settings=settings, db=db).answer("最新一期周报讲了什么")
            finally:
                db.close()

        self.assertEqual(len(result["citations"]), 7)
        user_payload = json.loads(post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertEqual(len(user_payload["evidence"]), 7)

    def test_codex_answer_backend_returns_openai_like_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            paths = AppPaths.from_root(root)
            disk = root / "volume"
            disk.mkdir()
            paths.data_dir.symlink_to(disk, target_is_directory=True)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = replace(
                    self._settings(root),
                    answer_backend="codex_subagent",
                    codex_bin="codex",
                    codex_model="gpt-5.5-test",
                    codex_reasoning_effort="high",
                )
                service = AnswerService(root=root, paths=paths, settings=settings, db=db)
                payload = {
                    "model": "unused",
                    "messages": [
                        {"role": "system", "content": "只使用证据。"},
                        {"role": "user", "content": "回答问题。"},
                    ],
                }

                def fake_run(command, **kwargs):  # type: ignore[no-untyped-def]
                    output_path = Path(command[command.index("-o") + 1])
                    self.assertTrue(output_path.is_relative_to(disk.resolve()))
                    output_path.write_text("回答 [E1]\n", encoding="utf-8")
                    result = Mock()
                    result.returncode = 0
                    result.stdout = "tokens used\n1,234\n"
                    result.stderr = ""
                    return result

                with (
                    patch("personal_kb.answer.shutil.which", return_value="/usr/bin/codex"),
                    patch("personal_kb.answer.subprocess.run", side_effect=fake_run) as run,
                ):
                    response = service._call_llm(payload)
            finally:
                db.close()

        self.assertEqual(response["choices"][0]["message"]["content"], "回答 [E1]")
        self.assertEqual(response["provider"], "codex_subagent")
        self.assertEqual(response["model"], "codex_subagent:gpt-5.5-test")
        self.assertEqual(response["usage"], {"total_tokens": 1234})
        command = run.call_args.args[0]
        self.assertIn("--ephemeral", command)
        self.assertIn("gpt-5.5-test", command)


if __name__ == "__main__":
    unittest.main()
