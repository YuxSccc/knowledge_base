from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from test_elasticsearch import _seed, _settings

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.retrieval.clients import ElasticsearchClient, _index_body
from personal_kb.retrieval.embedding_identity import EmbeddingSpace
from personal_kb.retrieval.indexing import ElasticsearchIndexService
from personal_kb.retrieval.search import ElasticsearchRetrievalService


def _http_response(method: str, status: int = 200, **payload) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request(method, "http://es/kb_test"))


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

    def _index_created_with(self, settings):
        with patch("personal_kb.retrieval.clients.httpx.put", return_value=_http_response("PUT", 201)) as put:
            ElasticsearchClient(settings=settings).create_index()
        return put.call_args.kwargs["json"]["mappings"]

    def test_same_dimension_index_from_another_space_requires_recreation(self) -> None:
        current = self._index_created_with(self.settings)
        legacy = _index_body(embedding_dimension=3)["mappings"]
        for scenario, changed, mapping in (
            ("model", replace(self.settings, embedding_model="model-b"), current),
            ("endpoint", replace(self.settings, embedding_base_url="https://different-provider.test/v1"), current),
            ("legacy", self.settings, legacy),
        ):
            with self.subTest(scenario=scenario), patch(
                "personal_kb.retrieval.clients.httpx.get",
                return_value=_http_response("GET", kb_test={"mappings": mapping}),
            ), patch("personal_kb.retrieval.clients.httpx.put") as put:
                with self.assertRaisesRegex(RuntimeError, "index --recreate"):
                    ElasticsearchClient(settings=changed).ensure_index()
                put.assert_not_called()

    def test_mapping_records_space_without_persisting_endpoint_secrets(self) -> None:
        settings = replace(
            self.settings,
            embedding_api_key="private-key",
            embedding_base_url="https://user:private-url-password@embedding.test/v1?token=private-url-token",
        )
        mapping = self._index_created_with(settings)
        space = mapping.get("_meta", {}).get("embedding_space", {})
        self.assertEqual(space.get("provider"), "openai_compatible_embedding")
        self.assertEqual(space.get("model"), "model-a")
        self.assertEqual(space.get("dimension"), 3)
        self.assertTrue(space.get("endpoint_id"))
        mapping_text = json.dumps(mapping)
        for secret in ("private-key", "private-url-password", "private-url-token"):
            self.assertNotIn(secret, mapping_text)
        rotated = self._index_created_with(replace(settings, embedding_api_key="rotated-key"))
        self.assertEqual(rotated, mapping)

    def test_unmarked_document_is_reembedded_and_new_document_is_skipped(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            service = ElasticsearchIndexService(paths=self.paths, settings=self.settings, db=self.db)
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            documents = service.builder.build(item)
            client.get_item_documents.return_value = [
                {"_id": document.id, "_source": {**document.payload, "embedding": [0.1] * 3}}
                for document in documents
            ]
            embedding.embed_texts.return_value = [[0.2] * 3 for _ in documents]
            self.assertEqual(service.index_items([item])[0]["status"], "indexed")
            indexed = [call.args[0] for call in client.index_document.call_args_list]
            self.assertTrue(all(document.payload.get("embedding_space_id") for document in indexed))
            client.get_item_documents.return_value = [
                {"_id": document.id, "_source": document.payload} for document in indexed
            ]
            self.assertEqual(service.index_items([item])[0]["reason"], "already_indexed")
            embedding.embed_texts.assert_called_once()

    def test_retrieval_uses_bm25_for_mismatched_mapping_and_filters_vectors_for_matching_space(self) -> None:
        old_mapping = self._index_created_with(self.settings)
        new_settings = replace(self.settings, embedding_model="model-b")
        new_mapping = self._index_created_with(new_settings)
        legacy_mapping = _index_body(embedding_dimension=3)["mappings"]
        artifact = SimpleNamespace(validated_schema={"mode": "topic_summary"}, catalog={}, to_dict=dict)
        for mapping, metadata_status, vector_status in (
            (old_mapping, 200, "rebuild_required"),
            (legacy_mapping, 200, "rebuild_required"),
            (new_mapping, 403, "metadata_unavailable"),
            (new_mapping, 200, "succeeded"),
        ):
            expected = vector_status == "succeeded"
            with self.subTest(vector_status=vector_status), patch(
                "personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser"
            ) as parser_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                "personal_kb.retrieval.search.DashScopeRerankClient"
            ), patch(
                "personal_kb.retrieval.clients.httpx.get",
                return_value=_http_response("GET", metadata_status, kb_test={"mappings": mapping}),
            ), patch(
                "personal_kb.retrieval.clients.httpx.post",
                return_value=_http_response("POST", hits={"hits": []}),
            ) as post:
                parser_cls.return_value.parse.return_value = artifact
                embedding = embedding_cls.return_value
                embedding.embed_query.return_value = [0.1] * 3
                service = ElasticsearchRetrievalService(root=self.root, paths=self.paths, settings=new_settings, db=self.db)
                result = service.retrieve("oil")
                self.assertEqual(post.call_count, 2 if expected else 1)
                self.assertEqual(embedding.embed_query.called, expected)
                self.assertEqual(result["retrieval_plan"]["vector_status"], vector_status)
                if expected:
                    filters = post.call_args.kwargs["json"]["query"]["script_score"]["query"]["bool"]["filter"]
                    self.assertIn({"term": {"embedding_space_id": EmbeddingSpace.from_settings(new_settings).id}}, filters)
                else:
                    self.assertIsNone(result["retrieval_plan"]["vector_request"])

    def _submit(self, service, embedding, item, *, batch_id="batch-1", recreate=False):
        embedding.upload_batch_file.return_value = "input-file"
        embedding.create_embedding_batch.return_value = {"id": batch_id, "status": "queued"}
        return service.index_items_batch([item], recreate=recreate)

    def _service(self, settings=None):
        return ElasticsearchIndexService(paths=self.paths, settings=settings or self.settings, db=self.db)

    def test_batches_only_collect_for_the_submitted_model_endpoint_and_index_generation(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.get_item_documents.return_value = []
            client.get_current_index_uuid.return_value = "original-es-index-uuid"
            self.assertEqual(self._submit(self._service(), embedding, item)[-1]["status"], "submitted")
            manifest_path = next(self.pending.glob("*.json"))
            manifest = json.loads(manifest_path.read_text())
            self._complete_batch(embedding, manifest)
            for scenario, settings, index_uuid in (
                ("model", replace(self.settings, embedding_model="model-b"), "original-es-index-uuid"),
                ("provider", replace(self.settings, embedding_base_url="https://other-embedding.test/v1"), "original-es-index-uuid"),
                ("ES server", replace(self.settings, es_url="http://other-es"), "original-es-index-uuid"),
                ("ES index", replace(self.settings, es_index="other_index"), "original-es-index-uuid"),
                ("ES generation", self.settings, "rebuilt-es-index-uuid"),
            ):
                with self.subTest(scenario=scenario):
                    client.get_current_index_uuid.return_value = index_uuid
                    result = self._service(settings).collect_batch_updates()
                    self.assertEqual(result[0]["status"], "blocked")
                    self.assertTrue(manifest_path.exists())
                    self.assertEqual(self.db.get_item_index_status(item["item_id"])["status"], "submitted")
                    client.index_document.assert_not_called()
                    embedding.get_batch.assert_not_called()
                    self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index"), [])
            client.get_current_index_uuid.return_value = "original-es-index-uuid"
            self.assertEqual(self._service().collect_batch_updates()[0]["status"], "indexed")
            self.assertEqual(client.index_document.call_count, len(manifest["documents"]))
            self.assertFalse(manifest_path.exists())
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index")[0]["model"], "model-a")

    def _complete_batch(self, embedding, manifest):
        embedding.get_batch.return_value = {"status": "completed", "output_file_id": "output-file"}
        embedding.download_file_text.return_value = "\n".join(
            json.dumps({
                "custom_id": doc["custom_id"],
                "body": {"data": [{"embedding": [0.2] * 3}], "usage": {"input_tokens": 1}},
            })
            for doc in manifest["documents"]
        )

    def test_batch_rechecks_index_after_downloading_output(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.get_item_documents.return_value = []
            client.get_current_index_uuid.return_value = "original-es-index-uuid"
            self._submit(self._service(), embedding, item)
            manifest_path = next(self.pending.glob("*.json"))
            self._complete_batch(embedding, json.loads(manifest_path.read_text()))
            client.get_current_index_uuid.side_effect = ["original-es-index-uuid", "recreated-es-index-uuid"]
            result = self._service().collect_batch_updates()
            self.assertEqual(result[0]["status"], "failed")
            self.assertTrue(manifest_path.exists())
            client.index_document.assert_not_called()
            client.delete_documents.assert_not_called()
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index"), [])

    def test_old_manifest_can_be_archived_and_resubmitted_without_writeback(self) -> None:
        item = _seed(self.db, self.paths)
        self.pending.mkdir(parents=True)
        filename = "legacy.json"
        (self.pending / filename).write_text(json.dumps({
            "schema_version": 1,
            "batch_id": "batch-legacy",
            "model": self.settings.embedding_model,
            "embedding_dimension": 3,
            "items": [{"item_id": item["item_id"]}],
        }))
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            client = client_cls.return_value
            client.get_item_documents.return_value = []
            client.get_current_index_uuid.return_value = "original-es-index-uuid"
            embedding = embedding_cls.return_value
            result = self._submit(self._service(), embedding, item)
            embedding.get_batch.assert_not_called()
            client.index_document.assert_not_called()
            self.assertEqual([entry["status"] for entry in result], ["blocked", "submitted"])
            self.assertTrue((self.pending.parent / "completed" / filename).exists())

    def test_recreate_does_not_collect_or_block_on_batch_for_previous_index_generation(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.get_item_documents.return_value = []
            client.get_current_index_uuid.return_value = "old-uuid"
            self.assertEqual(self._submit(self._service(), embedding, item)[-1]["status"], "submitted")
            client.get_current_index_uuid.return_value = "new-uuid"
            result = self._submit(self._service(), embedding, item, batch_id="batch-2", recreate=True)
            self.assertEqual(result[-1]["status"], "submitted")
            embedding.get_batch.assert_not_called()
            client.index_document.assert_not_called()
            self.assertEqual(len(list(self.pending.glob("*.json"))), 2)

    def test_other_config_can_submit_same_item_and_provider_batch_id_without_losing_manifest(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.get_item_documents.return_value = []
            client.get_current_index_uuid.return_value = "old-uuid"
            self._submit(self._service(), embedding, item)
            new_settings = replace(self.settings, es_index="second_index", embedding_model="model-b")
            client.get_current_index_uuid.return_value = "new-uuid"
            result = self._submit(self._service(new_settings), embedding, item)
            self.assertEqual([entry["status"] for entry in result], ["blocked", "submitted"])
            embedding.get_batch.assert_not_called()
            manifests = [json.loads(path.read_text()) for path in self.pending.glob("*.json")]
            self.assertEqual(len(manifests), 2)
            self.assertEqual({manifest["batch_id"] for manifest in manifests}, {"batch-1"})
            self.assertEqual({manifest["embedding_space"]["model"] for manifest in manifests}, {"model-a", "model-b"})

    def test_batch_target_uuid_is_read_from_current_index_metadata(self) -> None:
        mappings = self._index_created_with(self.settings)
        with patch(
            "personal_kb.retrieval.clients.httpx.get",
            return_value=_http_response("GET", kb_test={"mappings": mappings, "settings": {"index": {"uuid": "es-uuid"}}}),
        ):
            self.assertEqual(ElasticsearchClient(settings=self.settings).get_current_index_uuid(), "es-uuid")
            changed = replace(self.settings, embedding_model="model-b")
            self.assertIsNone(ElasticsearchClient(settings=changed).get_current_index_uuid())

    def test_recreate_then_delete_all_on_other_target_leaves_original_batch_collectable(self) -> None:
        item = _seed(self.db, self.paths)
        with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
            "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
        ) as embedding_cls:
            client = client_cls.return_value
            embedding = embedding_cls.return_value
            client.get_item_documents.return_value = []
            client.get_current_index_uuid.return_value = "original-uuid"
            self._submit(self._service(), embedding, item, batch_id="original-batch")
            original_manifest_path = next(self.pending.glob("*.json"))
            original_manifest = json.loads(original_manifest_path.read_text())

            other_settings = replace(self.settings, es_index="second_index", embedding_model="model-b")
            other = self._service(other_settings)
            client.get_current_index_uuid.return_value = "new-uuid"
            self.assertEqual(self._submit(other, embedding, item, batch_id="other-batch", recreate=True)[-1]["status"], "submitted")
            other.delete_items(delete_all=True)
            client.get_current_index_uuid.return_value = None
            results = other.collect_batch_updates()
            self.assertEqual({entry["reason"] for entry in results}, {"batch_config_mismatch", "index_invalidated"})
            self.assertEqual(list(self.pending.glob("*.json")), [original_manifest_path])
            embedding.get_batch.assert_not_called()
            client.index_document.assert_not_called()
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index"), [])

            client.get_current_index_uuid.return_value = "original-uuid"
            self._complete_batch(embedding, original_manifest)
            results = self._service().collect_batch_updates()
            self.assertEqual([entry["status"] for entry in results], ["indexed"])
            embedding.get_batch.assert_called_once_with("original-batch")
            self.assertEqual(self.db.list_llm_usage_events(operation="embedding_index")[0]["model"], "model-a")
