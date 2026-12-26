from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_retrieval import _now, _seed, _settings

from personal_kb.app import KnowledgeBaseApp
from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.retrieval.embedding_identity import EMBEDDING_SPACE_FIELD, EmbeddingSpace
from personal_kb.retrieval.indexing import IndexService
from personal_kb.retrieval.local_index import LocalIndex


class InterruptedIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = KnowledgeBaseApp(Path(directory.name))
        self.addCleanup(self.app.db.close)
        self.index = LocalIndex(paths=self.app.paths, settings=self.app.settings)
        current = _seed(self.app.db, self.app.paths)
        self.documents = self.app.index_service.builder.build(current)
        vectors = [[0.1] * self.app.settings.embedding_dimension for _ in self.documents]
        with patch.object(self.app.index_service.embedding_client, "embed_texts", return_value=vectors):
            self.app.index("item_a")
        self.original_status = self.app.db.get_item_index_status("item_a")
        for item_id, day in [("item_b", "03"), ("item_c", "02")]:
            item = _seed(self.app.db, self.app.paths, item_id=item_id)
            self.app.db.upsert_item({**item, "source_published_at": f"2026-04-{day}T00:00:00+08:00"})

    def _interrupt_first_embedding(self, *, recreate: bool) -> None:
        with (
            patch.object(self.app.index_service.embedding_client, "embed_texts", side_effect=RuntimeError("provider failed")) as embed,
            self.assertLogs("personal_kb.retrieval.indexing", level="ERROR") as logs,
            self.assertRaisesRegex(RuntimeError, "provider failed"),
        ):
            self.app.index(recreate=recreate)
        embed.assert_called_once()
        self.assertIn("item_id=item_b position=1/3", logs.output[-1])
        failed = self.app.db.get_item_index_status("item_b")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error_text"], "provider failed")

    def test_incremental_failure_preserves_unattempted_items(self) -> None:
        self._interrupt_first_embedding(recreate=False)
        self.assertTrue(self.index.item_is_current(self.documents))
        self.assertEqual(self.app.db.get_item_index_status("item_a"), self.original_status)
        self.assertIsNone(self.app.db.get_item_index_status("item_c"))

    def test_recreation_failure_leaves_unattempted_items_unindexed(self) -> None:
        self._interrupt_first_embedding(recreate=True)
        self.assertFalse(self.index.item_is_current(self.documents))
        self.assertIsNone(self.app.db.get_item_index_status("item_a"))
        self.assertIsNone(self.app.db.get_item_index_status("item_c"))

    def test_single_item_setup_failure_preserves_healthy_index(self) -> None:
        with patch.object(LocalIndex, "ensure_index", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                self.app.index("item_a")
        self.assertEqual(self.app.db.get_item_index_status("item_a"), self.original_status)


class IndexingTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.paths = AppPaths.from_root(root)
        self.paths.ensure()
        self.db = Database(self.paths.meta_db)
        self.addCleanup(self.db.close)
        self.settings = replace(_settings(root), embedding_model="text-embedding-v4", embedding_dimension=3)
        self.item = _seed(self.db, self.paths)
        self.pending = self.paths.tool_cache_dir / "index_batches" / "pending"
        client = patch("personal_kb.retrieval.indexing.LocalIndex")
        self.client = client.start().return_value
        self.addCleanup(client.stop)
        self.client.item_is_current.return_value = False
        self.client.get_current_index_uuid.return_value = "test-index-uuid"
        self.client.replace_item.return_value = 1
        embedding = patch("personal_kb.retrieval.indexing.DashScopeEmbeddingClient")
        self.embedding = embedding.start().return_value
        self.addCleanup(embedding.stop)
        self.embedding.embed_texts.return_value = [[0.1] * 3, [0.2] * 3]
        self.embedding.upload_batch_file.return_value = "file_input"
        self.embedding.create_embedding_batch.return_value = {"id": "batch_embed", "status": "validating"}
        self.service = IndexService(paths=self.paths, settings=self.settings, db=self.db)

    def test_index_rejects_incomplete_or_invalid_vectors_before_replacing_any_cards(self) -> None:
        for vectors in ([[0.1] * 3], [[0.1] * 3] * 3, [[0.1] * 3, []]):
            with self.subTest(vectors=vectors):
                self.embedding.embed_texts.return_value = vectors
                with self.assertRaisesRegex(RuntimeError, "embedding"):
                    self.service.index_items([self.item])
                self.client.replace_item.assert_not_called()
                self.client.delete_items.assert_not_called()
                self.assertEqual(self.db.get_item_index_status("item_a")["status"], "failed")

    def test_index_deletes_stale_docs_when_note_is_not_supported(self) -> None:
        old_item = _seed(self.db, self.paths, item_id="item_old", v2=False)
        self.db.upsert_item_index_status(
            {
                "item_id": "item_old",
                "backend": "sqlite",
                "status": "succeeded",
                "document_count": 2,
                "updated_at": _now(),
            }
        )
        self.client.delete_items.return_value = {"deleted": 2}
        result = self.service.index_items([old_item])[0]
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "missing_supported_normalized_note")
        self.assertEqual(result["deleted_stale_documents"], 2)
        self.client.delete_items.assert_called_once_with(["item_old"])
        self.embedding.embed_texts.assert_not_called()
        self.assertIsNone(self.db.get_item_index_status("item_old"))

    def _assert_replaced_once(self) -> None:
        self.client.replace_item.assert_called_once()
        documents = self.client.replace_item.call_args.args[0]
        self.assertEqual([doc.id for doc in documents], ["item_a::card::1", "item_a::card::2"])
        self.assertEqual([doc.payload["embedding"] for doc in documents], [[0.1] * 3, [0.2] * 3])
        space_id = EmbeddingSpace.from_settings(self.settings).id
        self.assertTrue(all(doc.payload[EMBEDDING_SPACE_FIELD] == space_id for doc in documents))
        self.client.delete_items.assert_not_called()
        status = self.db.get_item_index_status("item_a")
        self.assertEqual(status["backend"], "sqlite")
        self.assertEqual(status["status"], "succeeded")
        self.assertEqual(status["document_count"], 2)
        self.assertEqual(status["note_updated_at"], _now())

    def test_index_replaces_all_cards_once_and_records_usage_and_stale_count(self) -> None:
        self.embedding.last_usage = {"prompt_tokens": 12, "completion_tokens": 0, "total_tokens": 12}
        self.embedding.last_usage_events = [{"usage": self.embedding.last_usage}]
        result = self.service.index_items([self.item])[0]
        self.assertEqual(result["status"], "indexed")
        self.assertEqual(result["deleted_stale_documents"], 1)
        self.assertEqual(result["embedding_usage"]["total_tokens"], 12)
        events = self.db.list_llm_usage_events(scope_type="item", scope_id="item_a", operation="embedding_index")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["model"], self.settings.embedding_model)
        self.assertEqual(events[0]["usage_json"]["total_tokens"], 12)
        self.client.ensure_index.assert_called_once()
        self._assert_replaced_once()

    def test_current_docs_skip_sync_and_batch_embedding_requests(self) -> None:
        self.client.item_is_current.return_value = True
        for index in (self.service.index_items, self.service.index_items_batch):
            result = index([self.item])[0]
            self.assertEqual(
                result, {"item_id": "item_a", "status": "skipped", "reason": "already_indexed", "documents": 2}
            )
            self.assertEqual(self.db.get_item_index_status("item_a")["status"], "succeeded")
            self.client.item_is_current.assert_called_with(self.service.builder.build(self.item))
        self.embedding.embed_texts.assert_not_called()
        self.embedding.upload_batch_file.assert_not_called()
        self.client.delete_items.assert_not_called()
        self.client.replace_item.assert_not_called()

    def test_index_failure_keeps_existing_docs_until_retry(self) -> None:
        self.client.replace_item.side_effect = [RuntimeError("write failed"), 1]
        with self.assertRaisesRegex(RuntimeError, "write failed"):
            self.service.index_items([self.item])
        self.client.delete_items.assert_not_called()
        self.assertEqual(self.db.get_item_index_status("item_a")["status"], "failed")
        self.assertEqual(self.service.index_items([self.item])[0]["status"], "indexed")
        self.assertEqual(self.db.get_item_index_status("item_a")["status"], "succeeded")

    def _submit_batch(self) -> dict:
        result = self.service.index_items_batch([self.item])[-1]
        self.assertEqual(result["item_id"], "item_a")
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["batch_id"], "batch_embed")
        manifests = list(self.pending.glob("*.json"))
        self.assertEqual(len(manifests), 1)
        return json.loads(manifests[0].read_text(encoding="utf-8"))

    def test_index_batch_submits_embedding_batch_file(self) -> None:
        manifest = self._submit_batch()
        self.embedding.upload_batch_file.assert_called_once()
        request_file = self.embedding.upload_batch_file.call_args.args[0]
        rows = [json.loads(line) for line in request_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["url"] for row in rows}, {"/v1/embeddings"})
        self.assertEqual(rows[0]["body"]["model"], self.settings.embedding_model)
        self.assertEqual(rows[0]["body"]["dimensions"], 3)
        status = self.db.get_item_index_status("item_a")
        self.assertEqual(status["backend"], "sqlite")
        self.assertEqual(status["status"], "submitted")
        self.assertEqual(status["document_count"], 2)
        self.assertEqual(manifest["schema_version"], 3)
        self.assertEqual(manifest["stage"], "embedding_index")
        self.assertEqual(manifest["batch_id"], "batch_embed")
        self.assertEqual(manifest["embedding_space"], EmbeddingSpace.from_settings(self.settings).metadata())
        self.assertEqual(manifest["index_target"], {"backend": "sqlite", "index_uuid": "test-index-uuid"})
        self.assertEqual(len(manifest["documents"]), 2)
        self.assertNotIn("existing_document_ids", manifest["items"][0])

    def _complete_batch(self, documents: list[dict]) -> dict:
        self.embedding.get_batch.return_value = {
            "id": "batch_embed",
            "status": "completed",
            "output_file_id": "file_output",
        }
        self.embedding.download_file_text.return_value = "\n".join(
            json.dumps(
                {
                    "custom_id": document["custom_id"],
                    "response": {
                        "status_code": 200,
                        "body": {
                            "data": [{"index": 0, "embedding": [index / 10] * 3}],
                            "usage": {"input_tokens": 11 + index, "total_tokens": 11 + index},
                        },
                    },
                }
            )
            for index, document in enumerate(documents, start=1)
        )
        return self.service.index_items_batch([], collect_only=True)[0]

    def test_index_batch_collects_embeddings_and_replaces_all_cards(self) -> None:
        manifest = self._submit_batch()
        result = self._complete_batch(manifest["documents"])
        self.assertEqual(result["item_id"], "item_a")
        self.assertEqual(result["status"], "indexed")
        self.assertEqual(result["documents"], 2)
        self.assertEqual(result["deleted_stale_documents"], 1)
        self._assert_replaced_once()
        events = self.db.list_llm_usage_events(scope_type="item", scope_id="item_a", operation="embedding_index")
        self.assertEqual(events[0]["usage_json"]["total_tokens"], 25)
        self.assertFalse(list(self.pending.glob("*.json")))
        self.assertEqual(len(list((self.pending.parent / "completed").glob("*.json"))), 1)

    def test_missing_batch_output_does_not_replace_existing_cards(self) -> None:
        manifest = self._submit_batch()
        result = self._complete_batch(manifest["documents"][:1])
        self.assertEqual(result["status"], "failed")
        self.assertIn("missing output", result["error_text"])
        self.client.replace_item.assert_not_called()
        self.assertEqual(self.db.get_item_index_status("item_a")["status"], "failed")

    def test_incomplete_batch_manifest_does_not_replace_existing_cards(self) -> None:
        manifest = self._submit_batch()
        manifest["documents"].pop()
        next(self.pending.glob("*.json")).write_text(json.dumps(manifest), encoding="utf-8")
        result = self._complete_batch(manifest["documents"])
        self.assertEqual(result["status"], "failed")
        self.client.replace_item.assert_not_called()

    def test_transient_batch_write_failure_keeps_manifest_for_retry(self) -> None:
        manifest = self._submit_batch()
        self.client.replace_item.side_effect = [RuntimeError("index unavailable"), 0]
        with self.assertLogs("personal_kb.retrieval.indexing", level="ERROR"):
            result = self._complete_batch(manifest["documents"])
        self.assertEqual(result["reason"], "collect_failed")
        self.assertTrue(list(self.pending.glob("*.json")))
        self.assertFalse(self.db.list_llm_usage_events(operation="embedding_index"))
        self.assertEqual(self.service.collect_batch_updates()[0]["status"], "indexed")
        self.assertFalse(list(self.pending.glob("*.json")))
        self.embedding.upload_batch_file.assert_called_once()
        self.assertEqual(len(self.db.list_llm_usage_events(operation="embedding_index")), 1)

    def test_pending_batch_blocks_resubmission_even_for_unknown_remote_status(self) -> None:
        self._submit_batch()
        for status in ("queued", "running", "unexpected"):
            with self.subTest(status=status):
                self.embedding.get_batch.return_value = {"status": status}
                result = self.service.index_items_batch([self.item])
                self.assertEqual(result[0]["status"], "pending_batch")
                self.assertEqual(result[0]["remote_status"], status)
                self.assertEqual(result[1]["reason"], "pending_batch")
        self.embedding.upload_batch_file.assert_called_once()
        self.client.replace_item.assert_not_called()

    def test_retry_after_a_partial_batch_write_does_not_reapply_successful_items(self) -> None:
        second = _seed(self.db, self.paths, item_id="item_b")
        self.service.index_items_batch([self.item, second])
        manifest = json.loads(next(self.pending.glob("*.json")).read_text())
        self.client.replace_item.side_effect = [0, RuntimeError("index unavailable"), 0, 0]
        with self.assertLogs("personal_kb.retrieval.indexing", level="ERROR"):
            self.assertEqual(self._complete_batch(manifest["documents"])["reason"], "collect_failed")
        self.service.collect_batch_updates()
        calls = [call.args[0][0].item_id for call in self.client.replace_item.call_args_list]
        self.assertEqual(calls, ["item_a", "item_b", "item_b"])
        usages = self.db.list_llm_usage_events(operation="embedding_index")
        self.assertCountEqual([event["scope_id"] for event in usages], ["item_a", "item_b"])
        self.assertFalse(list(self.pending.glob("*.json")))

    def test_collection_rechecks_manifest_identity_after_remote_poll(self) -> None:
        manifest = self._submit_batch()
        path = next(self.pending.glob("*.json"))

        def swap_target(batch_id):
            manifest["index_target"]["index_uuid"] = "foreign-index"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            return {"id": batch_id, "status": "completed", "output_file_id": "file_output"}

        self.embedding.get_batch.side_effect = swap_target
        result = self._complete_batch(manifest["documents"])
        self.assertEqual(result["status"], "blocked")
        self.client.replace_item.assert_not_called()
        self.embedding.download_file_text.assert_not_called()
        self.assertTrue(path.exists())
