from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.query_parser_llm import extract_json_object, normalize_llm_base_url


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


if __name__ == "__main__":
    unittest.main()
