from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.query_schema import CanonicalQuery, QueryParserCatalog, SortClause, TimeRange


class QuerySchemaTests(unittest.TestCase):
    def test_canonical_query_round_trip(self) -> None:
        payload = {
            "mode": "item_summary",
            "creators": ["Ariston"],
            "organizations": ["地平线"],
            "time_range": {"preset": "latest", "gte": None, "lte": None},
            "source_types": ["zsxq_pdf_document"],
            "series": ["weekly_wrap"],
            "topics": ["美元指数"],
            "focus_types": ["overview", "viewpoint"],
            "sort": [
                {"field": "published_at", "order": "desc"},
                {"field": "relevance", "order": "desc"},
            ],
            "limit_items": 1,
        }
        parsed = CanonicalQuery.from_dict(payload)
        self.assertEqual(parsed.mode, "item_summary")
        self.assertEqual(parsed.time_range.preset, "latest")
        self.assertEqual(parsed.organizations, ["地平线"])
        self.assertEqual(parsed.to_dict(), payload)

    def test_invalid_mode_rejected(self) -> None:
        with self.assertRaises(ValueError):
            CanonicalQuery.from_dict({"mode": "comparison", "sort": []})

    def test_invalid_sort_field_rejected(self) -> None:
        with self.assertRaises(ValueError):
            CanonicalQuery.from_dict(
                {
                    "mode": "topic_summary",
                    "sort": [{"field": "score", "order": "desc"}],
                }
            )

    def test_invalid_sort_order_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SortClause(field="relevance", order="down")

    def test_time_range_supports_preset_and_explicit_bounds(self) -> None:
        parsed = CanonicalQuery.from_dict(
            {
                "mode": "discover_recent",
                "time_range": {
                    "preset": "recent",
                    "gte": "2026-04-01T00:00:00+08:00",
                    "lte": "2026-04-04T00:00:00+08:00",
                },
                "sort": [{"field": "published_at", "order": "desc"}],
            }
        )
        self.assertEqual(parsed.time_range.preset, "recent")
        self.assertEqual(parsed.time_range.gte, "2026-04-01T00:00:00+08:00")
        self.assertEqual(parsed.time_range.lte, "2026-04-04T00:00:00+08:00")

    def test_focus_types_can_be_empty(self) -> None:
        parsed = CanonicalQuery.from_dict({"mode": "topic_summary", "focus_types": [], "sort": []})
        self.assertEqual(parsed.focus_types, [])

    def test_parser_catalog_serializes(self) -> None:
        catalog = QueryParserCatalog(
            source_type_catalog=["bilibili_video", "zsxq_pdf_document"],
            focus_type_catalog=["overview", "viewpoint"],
        )
        payload = catalog.to_dict()
        self.assertEqual(payload["source_type_catalog"][0], "bilibili_video")
        self.assertEqual(json.loads(json.dumps(payload, ensure_ascii=False)), payload)

    def test_positive_limits_required(self) -> None:
        with self.assertRaises(ValueError):
            CanonicalQuery.from_dict(
                {
                    "mode": "topic_summary",
                    "limit_items": 0,
                    "sort": [],
                }
            )

    def test_sort_defaults_can_be_empty_for_parser_output(self) -> None:
        parsed = CanonicalQuery.from_dict({"mode": "topic_summary"})
        self.assertEqual(parsed.sort, [])

    def test_time_range_rejects_unknown_preset(self) -> None:
        with self.assertRaises(ValueError):
            TimeRange(preset="last_month")


if __name__ == "__main__":
    unittest.main()
