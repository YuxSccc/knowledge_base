from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.series import SERIES_DEFINITIONS, SeriesClassifier, classify_item_series
from personal_kb.storage import item_paths, write_json


def _now() -> str:
    return "2026-04-01T00:00:00+08:00"


def _seed_item(db: Database, paths: AppPaths, *, item_id: str = "item_weekly") -> dict:
    creator = {
        "creator_id": "creator_a",
        "source_type": "zsxq_creator",
        "canonical_key": "zsxq:creator:a",
        "display_name": "Creator A",
        "source_url": "https://wx.zsxq.com/group/51112284418814",
        "source_native": {},
        "created_at": _now(),
        "updated_at": _now(),
    }
    db.upsert_creator(creator)
    item = {
        "item_id": item_id,
        "source_type": "zsxq_pdf_document",
        "canonical_key": f"zsxq:file:{item_id}",
        "source_url": "https://wx.zsxq.com/group/51112284418814",
        "title": "26-03-29 《WEEKLY WRAP》",
        "creator_id": "creator_a",
        "source_published_at": _now(),
        "source_published_at_raw": _now(),
        "source_timezone": "Asia/Shanghai",
        "ingested_at": _now(),
        "group_key": "51112284418814",
        "group_title": "跨市场资产策略笔记",
        "sequence_no": None,
        "variant_label": None,
        "source_native": {
            "platform": "zsxq",
            "group_id": "51112284418814",
            "group_name": "跨市场资产策略笔记",
            "file_name": "26-03-29 《WEEKLY WRAP》.pdf",
            "organization_name": "Research Org",
        },
        "status": "ready",
        "updated_at": _now(),
    }
    db.upsert_item(item)
    db.upsert_series_definition(
        {
            "series_id": "weekly_wrap",
            "name": "WEEKLY WRAP",
            "query_description": "Weekly PDF report covering broad markets.",
            "classifier_description": "Published as a PDF with WEEKLY WRAP in the title or file name.",
            "organization_name": "Research Org",
            "creators": ["Creator A"],
            "source_types": ["zsxq_pdf_document"],
            "enabled": 1,
            "created_at": _now(),
            "updated_at": _now(),
        }
    )
    note_json = {
        "schema_version": 2,
        "creator": "Creator A",
        "title": item["title"],
        "canonical_title": item["title"],
        "source_type": item["source_type"],
        "source_url": item["source_url"],
        "published_at": item["source_published_at"],
        "generated_at": _now(),
        "series": [],
        "organizations": [],
        "source_shape": "roundup",
        "coverage_density": "broad",
        "time_sensitivity": "high",
        "doc_description": "weekly summary",
        "doc_summary": "weekly summary",
        "primary_topics": ["全球市场"],
        "secondary_topics": [],
        "canonical_terms": ["全球市场"],
        "surface_terms": ["WEEKLY WRAP"],
        "topic_cards": [
            {
                "topic": "全球市场",
                "types": ["overview"],
                "summary": "weekly summary",
                "details": ["weekly summary"],
                "canonical_terms": ["全球市场"],
                "surface_terms": ["WEEKLY WRAP"],
                "instruments": [],
                "entities": [],
                "time_horizon": "",
                "evidence_refs": [],
            }
        ],
        "quality_flags": [],
    }
    db.upsert_normalized_note(
        {
            "note_id": "note_weekly",
            "item_id": item_id,
            "provider": "test",
            "model_name": "test",
            "status": "succeeded",
            "note_json": note_json,
            "generated_at": _now(),
            "updated_at": _now(),
            "error_text": None,
        }
    )
    item_paths(paths, item_id).ensure()
    write_json(item_paths(paths, item_id).normalized_dir / "structured_note.json", note_json)
    return db.get_item(item_id)


class ConcurrentSeriesTests(unittest.TestCase):
    def setUp(self) -> None:
        from personal_kb.app import KnowledgeBaseApp

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = KnowledgeBaseApp(Path(directory.name))
        self.addCleanup(self.app.db.close)
        self.item_id = _seed_item(self.app.db, self.app.paths)["item_id"]
        self.structured = item_paths(self.app.paths, self.item_id).normalized_dir / "structured_note.json"

    def test_delete_after_classification_snapshot_does_not_restore_note(self) -> None:
        def classify_then_delete(*args):
            series = classify_item_series(*args)
            self.app.delete_note(self.item_id)
            return series

        with patch("personal_kb.series.classify_item_series", side_effect=classify_then_delete):
            result = self.app.classify_series(self.item_id)
        self.assertIsNone(self.app.db.get_normalized_note(self.item_id))
        self.assertFalse(self.structured.exists())
        self.assertEqual(result[0]["status"], "skipped")

    def test_new_normalization_after_classification_snapshot_wins(self) -> None:
        replacement = {"doc_summary": "New summary", "series": []}

        def classify_then_normalize(*args):
            series = classify_item_series(*args)
            with self.app.normalizer.batch_store.item_lock(self.item_id) as acquired:
                self.assertTrue(acquired)
                self.app.normalizer.notes.publish(
                    item_id=self.item_id,
                    canonical=replacement,
                    raw_payload={},
                    provider="new",
                    model_name="new",
                    generated_at="2026-04-02T00:00:00+08:00",
                )
            return series

        with patch("personal_kb.series.classify_item_series", side_effect=classify_then_normalize):
            result = self.app.classify_series(self.item_id)
        note = self.app.db.get_normalized_note(self.item_id)
        self.assertEqual(note["note_json"], replacement)
        self.assertEqual(note["provider"], "new")
        self.assertEqual(json.loads(self.structured.read_text(encoding="utf-8")), replacement)
        self.assertEqual(result[0]["status"], "skipped")

    def test_series_write_holds_normalize_lock_through_file_replace(self) -> None:
        def verify_lock(path, payload):
            with self.app.normalizer.batch_store.item_lock(self.item_id) as acquired:
                self.assertFalse(acquired)
            write_json(path, payload)

        with patch("personal_kb.normalization.notes.write_json", side_effect=verify_lock) as write:
            self.assertEqual(self.app.classify_series(self.item_id)[0]["status"], "updated")
        write.assert_called_once_with(self.structured, self.app.db.get_normalized_note(self.item_id)["note_json"])


class SeriesClassifierTests(unittest.TestCase):
    def test_series_definitions_do_not_expose_match_rules(self) -> None:
        for definition in SERIES_DEFINITIONS:
            self.assertNotIn("match_rules", definition.to_dict())

    def test_classify_series_updates_db_and_structured_note_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed_item(db, paths)
                classifier = SeriesClassifier(root=root, db=db)
                first = classifier.classify_items([item])
                second = classifier.classify_items([db.get_item("item_weekly")])
                self.assertEqual(first[0]["status"], "updated")
                self.assertEqual(second[0]["status"], "skipped")
                note = db.get_normalized_note("item_weekly")["note_json"]
                self.assertEqual([row["id"] for row in note["series"]], ["weekly_wrap"])
                self.assertEqual(note["organizations"], ["Research Org"])
                structured = json.loads((item_paths(paths, "item_weekly").normalized_dir / "structured_note.json").read_text(encoding="utf-8"))
                self.assertEqual(structured["series"][0]["id"], "weekly_wrap")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
