from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.query_catalog import build_query_parser_catalog


def _now() -> str:
    return "2026-04-01T00:00:00+08:00"


def _v2_note(*, creator: str, source_type: str) -> dict:
    return {
        "schema_version": 2,
        "creator": creator,
        "title": "note",
        "canonical_title": "note",
        "source_type": source_type,
        "source_url": "https://example.com",
        "published_at": _now(),
        "generated_at": _now(),
        "series": [],
        "organizations": [],
        "source_shape": "deep_dive",
        "coverage_density": "balanced",
        "time_sensitivity": "medium",
        "doc_description": "description",
        "doc_summary": "summary",
        "primary_topics": ["大豆"],
        "secondary_topics": [],
        "canonical_terms": ["大豆"],
        "surface_terms": [],
        "topic_cards": [
            {
                "topic": "大豆",
                "types": ["viewpoint"],
                "summary": "大豆观点",
                "details": ["大豆观点细节"],
                "canonical_terms": ["大豆"],
                "surface_terms": [],
                "instruments": [],
                "entities": [],
                "time_horizon": "",
                "evidence_refs": [],
            }
        ],
        "quality_flags": [],
    }


def _seed_creator_item(db: Database, *, creator_id: str, display_name: str, source_type: str, item_id: str) -> None:
    db.upsert_creator(
        {
            "creator_id": creator_id,
            "source_type": source_type,
            "canonical_key": f"creator:{creator_id}",
            "display_name": display_name,
            "source_url": "",
            "source_native": {},
            "created_at": _now(),
            "updated_at": _now(),
        }
    )
    db.upsert_item(
        {
            "item_id": item_id,
            "source_type": source_type,
            "canonical_key": f"item:{item_id}",
            "source_url": "https://example.com",
            "title": "title",
            "creator_id": creator_id,
            "source_published_at": _now(),
            "source_published_at_raw": _now(),
            "source_timezone": "Asia/Shanghai",
            "ingested_at": _now(),
            "group_key": None,
            "group_title": None,
            "sequence_no": None,
            "variant_label": None,
            "source_native": {},
            "status": "ready",
            "updated_at": _now(),
        }
    )
    db.upsert_normalized_note(
        {
            "note_id": f"note:{item_id}",
            "item_id": item_id,
            "provider": "test",
            "model_name": "test",
            "status": "succeeded",
            "note_json": _v2_note(creator=display_name, source_type=source_type),
            "generated_at": _now(),
            "updated_at": _now(),
            "error_text": None,
        }
    )


class QueryCatalogTests(unittest.TestCase):
    def test_creator_catalog_uses_corpus_creators_without_builtin_personal_curations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = AppPaths.from_root(Path(tmp))
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                _seed_creator_item(
                    db,
                    creator_id="creator_xhs",
                    display_name="Creator",
                    source_type="xiaohongshu_live_replay",
                    item_id="item_xhs",
                )
                _seed_creator_item(
                    db,
                    creator_id="creator_bili",
                    display_name="CreatorPlatform",
                    source_type="bilibili_video",
                    item_id="item_bili",
                )
                catalog, manifest = build_query_parser_catalog(db)
                payload = catalog.to_dict()
                entries = {row["display_name"]: row for row in payload["creators_catalog"]}
                self.assertEqual(entries["Creator"]["aliases"], [])
                self.assertEqual(entries["CreatorPlatform"]["aliases"], [])
                self.assertEqual(entries["Creator"]["source_types"], ["xiaohongshu_live_replay"])
                self.assertEqual(entries["CreatorPlatform"]["source_types"], ["bilibili_video"])
                self.assertEqual(manifest["queryable_item_pool"]["published_at_range"], {"gte": "2026-04-01", "lte": "2026-04-01"})
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
