from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_retrieval import _seed, _settings

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.retrieval.indexing import IndexService
from personal_kb.retrieval.local_index import LocalIndex


class EmbeddingIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.paths = AppPaths.from_root(self.root)
        self.paths.ensure()
        self.db = Database(self.paths.meta_db)
        self.addCleanup(self.db.close)
        self.settings = replace(_settings(self.root), embedding_model="model-a", embedding_dimension=3)
        self.pending = self.paths.tool_cache_dir / "index_batches" / "pending"

    def _submit(self, service, embedding, item, *, batch_id="batch-1", recreate=False):
        embedding.upload_batch_file.return_value = "input-file"
        embedding.create_embedding_batch.return_value = {"id": batch_id, "status": "queued"}
        return service.index_items_batch([item], recreate=recreate)

    def _service(self, settings=None):
        return IndexService(paths=self.paths, settings=settings or self.settings, db=self.db)

    def test_batches_only_collect_for_the_submitted_model_endpoint_and_index_generation(self) -> None:
        item = _seed(self.db, self.paths)
        with (
            patch("personal_kb.retrieval.indexing.LocalIndex") as client_cls,
            patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls,
        ):
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.item_is_current.return_value = False
            client.get_current_index_uuid.return_value = "original-index-uuid"
            self.assertEqual(self._submit(self._service(), embedding, item)[-1]["status"], "submitted")
            manifest_path = next(self.pending.glob("*.json"))
            manifest = json.loads(manifest_path.read_text())
            self._complete_batch(embedding, manifest)
            for scenario, settings, index_uuid in (
                ("model", replace(self.settings, embedding_model="model-b"), "original-index-uuid"),
                (
                    "provider",
                    replace(self.settings, embedding_base_url="https://other-embedding.test/v1"),
                    "original-index-uuid",
                ),
                ("index generation", self.settings, "rebuilt-index-uuid"),
            ):
                with self.subTest(scenario=scenario):
                    client.get_current_index_uuid.return_value = index_uuid
                    result = self._service(settings).collect_batch_updates()
                    self.assertEqual(result[0]["status"], "blocked")
                    self.assertTrue(manifest_path.exists())
                    self.assertEqual(self.db.get_item_index_status(item["item_id"])["status"], "submitted")
                    client.replace_item.assert_not_called()
                    embedding.get_batch.assert_not_called()
                    self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index"), [])
            client.get_current_index_uuid.return_value = "original-index-uuid"
            self.assertEqual(self._service().collect_batch_updates()[0]["status"], "indexed")
            client.replace_item.assert_called_once()
            self.assertEqual(len(client.replace_item.call_args.args[0]), len(manifest["documents"]))
            self.assertFalse(manifest_path.exists())
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index")[0]["model"], "model-a")

    def _complete_batch(self, embedding, manifest):
        embedding.get_batch.return_value = {"status": "completed", "output_file_id": "output-file"}
        embedding.download_file_text.return_value = "\n".join(
            json.dumps(
                {
                    "custom_id": doc["custom_id"],
                    "body": {"data": [{"embedding": [0.2] * 3}], "usage": {"input_tokens": 1}},
                }
            )
            for doc in manifest["documents"]
        )

    def test_batch_rechecks_index_after_downloading_output(self) -> None:
        item = _seed(self.db, self.paths)
        with (
            patch("personal_kb.retrieval.indexing.LocalIndex") as client_cls,
            patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls,
        ):
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.item_is_current.return_value = False
            client.get_current_index_uuid.return_value = "original-index-uuid"
            self._submit(self._service(), embedding, item)
            manifest_path = next(self.pending.glob("*.json"))
            self._complete_batch(embedding, json.loads(manifest_path.read_text()))
            client.get_current_index_uuid.side_effect = ["original-index-uuid", "recreated-index-uuid"]
            result = self._service().collect_batch_updates()
            self.assertEqual(result[0]["status"], "failed")
            self.assertTrue(manifest_path.exists())
            client.replace_item.assert_not_called()
            client.delete_items.assert_not_called()
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index"), [])

    def test_old_manifest_can_be_archived_and_resubmitted_without_writeback(self) -> None:
        item = _seed(self.db, self.paths)
        self.pending.mkdir(parents=True)
        filename = "legacy.json"
        (self.pending / filename).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "batch_id": "batch-legacy",
                    "model": self.settings.embedding_model,
                    "embedding_dimension": 3,
                    "items": [{"item_id": item["item_id"]}],
                }
            )
        )
        es_filename = "old-index.json"
        (self.pending / es_filename).write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "batch_id": "batch-old",
                    "es_target": {"index": "old", "index_uuid": "old-uuid"},
                    "items": [{"item_id": item["item_id"]}],
                }
            )
        )
        with (
            patch("personal_kb.retrieval.indexing.LocalIndex") as client_cls,
            patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls,
        ):
            client = client_cls.return_value
            client.item_is_current.return_value = False
            client.get_current_index_uuid.return_value = "original-index-uuid"
            embedding = embedding_cls.return_value
            result = self._submit(self._service(), embedding, item)
            embedding.get_batch.assert_not_called()
            client.replace_item.assert_not_called()
            self.assertEqual([entry["status"] for entry in result], ["blocked", "blocked", "submitted"])
            self.assertTrue((self.pending.parent / "completed" / filename).exists())
            self.assertTrue((self.pending.parent / "completed" / es_filename).exists())

    def test_recreate_does_not_collect_or_block_on_batch_for_previous_index_generation(self) -> None:
        item = _seed(self.db, self.paths)
        with (
            patch("personal_kb.retrieval.indexing.LocalIndex") as client_cls,
            patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls,
        ):
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.item_is_current.return_value = False
            client.get_current_index_uuid.return_value = "old-uuid"
            self.assertEqual(self._submit(self._service(), embedding, item)[-1]["status"], "submitted")
            client.get_current_index_uuid.return_value = "new-uuid"
            result = self._submit(self._service(), embedding, item, batch_id="batch-2", recreate=True)
            self.assertEqual(result[-1]["status"], "submitted")
            embedding.get_batch.assert_not_called()
            client.replace_item.assert_not_called()
            self.assertEqual(len(list(self.pending.glob("*.json"))), 2)

    def test_other_config_can_submit_same_item_and_provider_batch_id_without_losing_manifest(self) -> None:
        item = _seed(self.db, self.paths)
        with (
            patch("personal_kb.retrieval.indexing.LocalIndex") as client_cls,
            patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls,
        ):
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.item_is_current.return_value = False
            client.get_current_index_uuid.return_value = "old-uuid"
            self._submit(self._service(), embedding, item)
            new_settings = replace(self.settings, embedding_model="model-b")
            client.get_current_index_uuid.return_value = "new-uuid"
            result = self._submit(self._service(new_settings), embedding, item)
            self.assertEqual([entry["status"] for entry in result], ["blocked", "submitted"])
            embedding.get_batch.assert_not_called()
            manifests = [json.loads(path.read_text()) for path in self.pending.glob("*.json")]
            self.assertEqual(len(manifests), 2)
            self.assertEqual({manifest["batch_id"] for manifest in manifests}, {"batch-1"})
            self.assertEqual({manifest["embedding_space"]["model"] for manifest in manifests}, {"model-a", "model-b"})

    def test_batch_target_uuid_is_read_from_current_index_metadata(self) -> None:
        index = LocalIndex(paths=self.paths, settings=self.settings)
        index.ensure_index()
        index_uuid = index.get_current_index_uuid()
        self.assertTrue(index_uuid)
        changed = replace(self.settings, embedding_model="model-b")
        self.assertIsNone(LocalIndex(paths=self.paths, settings=changed).get_current_index_uuid())
        index.recreate_index()
        self.assertNotEqual(index.get_current_index_uuid(), index_uuid)

    def test_delete_all_invalidates_batches_for_all_previous_index_generations(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls:
            service = self._service()
            embedding = embedding_cls.return_value
            self._submit(service, embedding, item)
            self._submit(service, embedding, item, batch_id="batch-2", recreate=True)
            service.delete_items(delete_all=True)
            results = service.collect_batch_updates()
            self.assertEqual([entry["reason"] for entry in results], ["index_invalidated"] * 2)
            self.assertFalse(list(self.pending.glob("*.json")))
            embedding.get_batch.assert_not_called()
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index"), [])

    def test_sync_repairs_missing_vectors_and_skips_unchanged_items(self) -> None:
        item = _seed(self.db, self.paths)
        service = self._service()
        index = LocalIndex(paths=self.paths, settings=self.settings)
        with patch.object(service.embedding_client, "embed_texts", return_value=[[0.1] * 3, [0.2] * 3]) as embed:
            self.assertEqual(service.index_items([item])[0]["status"], "indexed")
            self.assertEqual(service.index_items([item])[0]["reason"], "already_indexed")
            self.assertEqual(embed.call_count, 1)
            with closing(sqlite3.connect(index.path)) as conn, conn:
                conn.execute("DELETE FROM vectors WHERE card_id = (SELECT min(card_id) FROM vectors)")
            self.assertFalse(index.item_is_current(service.builder.build(item)))
            self.assertEqual(service.index_items([item])[0]["status"], "indexed")
            self.assertEqual(embed.call_count, 2)
            self.assertTrue(index.item_is_current(service.builder.build(item)))

    def test_bad_vector_does_not_block_other_items_in_the_completed_batch(self) -> None:
        bad_item = _seed(self.db, self.paths, item_id="bad")
        good_item = _seed(self.db, self.paths, item_id="good")
        with patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient") as embedding_cls:
            embedding = embedding_cls.return_value
            service = self._service()
            embedding.upload_batch_file.return_value = "input"
            embedding.create_embedding_batch.return_value = {"id": "mixed-batch", "status": "queued"}
            service.index_items_batch([bad_item, good_item])
            manifest = json.loads(next(self.pending.glob("*.json")).read_text())
            self._complete_batch(embedding, manifest)
            rows = embedding.download_file_text.return_value.splitlines()
            first = json.loads(rows[0])
            first["body"]["data"][0]["embedding"] = [0.0] * 3
            rows[0] = json.dumps(first)
            embedding.download_file_text.return_value = "\n".join(rows)
            results = service.collect_batch_updates()
            self.assertEqual(
                [(r.get("item_id"), r["status"]) for r in results], [("bad", "failed"), ("good", "indexed")]
            )
            self.assertFalse(list(self.pending.glob("*.json")))
            index = LocalIndex(paths=self.paths, settings=self.settings)
            self.assertFalse(index.item_is_current(service.builder.build(bad_item)))
            self.assertTrue(index.item_is_current(service.builder.build(good_item)))
            self.assertEqual(self.db.get_item_index_status("bad")["status"], "failed")
