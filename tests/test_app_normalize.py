from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.app import KnowledgeBaseApp


class AppNormalizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.app = KnowledgeBaseApp(self.root)

    def tearDown(self) -> None:
        self.app.db.close()
        self.tempdir.cleanup()

    def _upsert_item(self, item_id: str, *, status: str) -> None:
        now = "2026-05-03T00:00:00+00:00"
        self.app.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "bilibili_video",
                "canonical_key": f"test:{item_id}",
                "source_url": f"https://example.com/{item_id}",
                "title": item_id,
                "creator_id": None,
                "source_published_at": now,
                "source_published_at_raw": now,
                "source_timezone": "+00:00",
                "ingested_at": now,
                "group_key": None,
                "group_title": None,
                "sequence_no": 1,
                "variant_label": None,
                "source_native": {},
                "status": status,
                "updated_at": now,
            }
        )

    def test_global_normalize_excludes_failed_items(self) -> None:
        self._upsert_item("item_ready", status="extracted")
        self._upsert_item("item_failed", status="failed")

        with (
            patch.object(self.app, "_ensure_export_assets", return_value=None),
            patch.object(self.app.normalizer, "normalize_items", return_value=[]) as normalize_mock,
        ):
            self.app.normalize(use_batch=True)

        normalized_items = normalize_mock.call_args.args[0]
        self.assertEqual([item["item_id"] for item in normalized_items], ["item_ready"])

    def test_explicit_failed_item_is_reported_as_skipped(self) -> None:
        self._upsert_item("item_failed", status="failed")

        with patch.object(self.app.normalizer, "normalize_items", return_value=[]) as normalize_mock:
            result = self.app.normalize("item_failed", use_batch=True)

        normalize_mock.assert_called_once_with([], use_batch=True)
        self.assertEqual(result, [{"item_id": "item_failed", "status": "skipped", "reason": "item_not_ready", "item_status": "failed"}])

    def test_collect_only_does_not_resolve_or_submit_items(self) -> None:
        self._upsert_item("item_ready", status="extracted")

        with (
            patch.object(self.app.normalizer, "collect_batch_updates", return_value=[{"status": "stage_completed"}]) as collect_mock,
            patch.object(self.app.normalizer, "normalize_items", return_value=[]) as normalize_mock,
        ):
            result = self.app.normalize(use_batch=True, collect_only=True)

        collect_mock.assert_called_once_with()
        normalize_mock.assert_not_called()
        self.assertEqual(result, [{"status": "stage_completed"}])

    def test_db_settings_override_without_mutating_environment_and_delete_falls_back(self) -> None:
        now = "2026-05-03T00:00:00+00:00"
        with patch.dict(os.environ, {"KB_LLM_MODEL": "env-model"}, clear=True):
            self.app.db.upsert_app_setting(
                {
                    "key": "KB_LLM_MODEL",
                    "value": "db-model",
                    "is_secret": 0,
                    "updated_at": now,
                }
            )
            self.app.reload_settings()

            self.assertEqual(self.app.settings.llm_model, "db-model")
            self.assertEqual(os.environ["KB_LLM_MODEL"], "env-model")

            self.app.db.delete_app_setting("KB_LLM_MODEL")
            self.app.reload_settings()

            self.assertEqual(self.app.settings.llm_model, "env-model")
            self.assertEqual(os.environ["KB_LLM_MODEL"], "env-model")

    def test_index_recreate_is_rejected_for_single_target(self) -> None:
        self._upsert_item("item_ready", status="extracted")

        with patch.object(self.app.es_index_service, "index_items", return_value=[]) as index_mock:
            result = self.app.index("item_ready", recreate=True)

        index_mock.assert_not_called()
        self.assertEqual(
            result,
            [
                {
                    "status": "rejected",
                    "reason": "recreate_requires_full_index",
                    "target": "item_ready",
                }
            ],
        )

    def test_index_failure_marks_normalized_items_as_failed(self) -> None:
        now = "2026-05-03T00:00:00+00:00"
        self._upsert_item("item_ready", status="extracted")
        self.app.db.upsert_normalized_note(
            {
                "note_id": "note:item_ready",
                "item_id": "item_ready",
                "provider": "test",
                "model_name": "test",
                "status": "succeeded",
                "note_json": {"schema_version": 3, "topic_cards": [{"topic": "A", "summary": "B"}]},
                "generated_at": now,
                "updated_at": now,
                "error_text": None,
            }
        )

        with patch.object(self.app.es_index_service, "index_items", side_effect=RuntimeError("es unavailable")):
            with self.assertRaises(RuntimeError):
                self.app.index("item_ready")

        index_status = self.app.db.get_item_index_status("item_ready")
        self.assertEqual(index_status["status"], "failed")
        self.assertEqual(index_status["note_updated_at"], now)
        self.assertEqual(index_status["error_text"], "es unavailable")


if __name__ == "__main__":
    unittest.main()
