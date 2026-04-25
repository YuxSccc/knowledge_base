from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.query_parser_llm import extract_json_object, normalize_llm_base_url
from personal_kb.query_schema_prompt import one_shot_parser_prompt


class QueryParserLLMTests(unittest.TestCase):
    def test_normalize_llm_base_url_keeps_v1_base(self) -> None:
        self.assertEqual(
            normalize_llm_base_url("https://dashscope.aliyuncs.com/compatible-mode/v1"),
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )

    def test_normalize_llm_base_url_strips_chat_completions_suffix(self) -> None:
        self.assertEqual(
            normalize_llm_base_url("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"),
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )

    def test_extract_json_object_accepts_fenced_json(self) -> None:
        payload = extract_json_object(
            """```json
            {"mode":"topic_summary","creators":[],"organizations":[],"time_range":{"preset":null,"gte":null,"lte":null},"source_types":[],"series":[],"topics":["大豆"],"focus_types":[],"sort":[],"limit_items":null}
            ```"""
        )
        self.assertEqual(payload["mode"], "topic_summary")
        self.assertEqual(payload["topics"], ["大豆"])

    def test_prompt_includes_runtime_date_context(self) -> None:
        prompt = one_shot_parser_prompt(
            query="三月下旬之亦周会讲了什么",
            catalog_payload={
                "runtime_context": {
                    "current_date": "2026-04-25",
                    "corpus_published_at_range": {"gte": "2026-01-01", "lte": "2026-04-20"},
                },
                "creators_catalog": [],
                "organization_catalog": [],
                "series_catalog": [],
                "source_type_catalog": [],
                "focus_type_catalog": [],
            },
        )
        self.assertIn("current_date=2026-04-25", prompt)
        self.assertIn("corpus_published_at_range=2026-01-01..2026-04-20", prompt)
        self.assertIn("三月下旬", prompt)


if __name__ == "__main__":
    unittest.main()
