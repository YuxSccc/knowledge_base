from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.elasticsearch import (
    DashScopeEmbeddingClient,
    ElasticsearchClient,
    ElasticsearchDocumentBuilder,
    ElasticsearchIndexService,
    ElasticsearchRetrievalService,
    _index_body,
)
from personal_kb.query_schema import CanonicalQuery
from personal_kb.retrieval.embedding_identity import EMBEDDING_SPACE_FIELD, EmbeddingSpace, endpoint_identity
from personal_kb.retrieval.ranking import group_by_item
from personal_kb.storage import item_paths, write_json


def _settings(root: Path) -> Settings:
    return Settings.from_env(root).__class__(
        **{
            **Settings.from_env(root).__dict__,
            "es_url": "http://es",
            "es_index": "kb_test",
            "es_timeout_seconds": 5,
        }
    )


def _now() -> str:
    return "2026-04-01T00:00:00+08:00"


def _query_bool(request: dict) -> dict:
    query = request["query"]
    if "function_score" in query:
        return query["function_score"]["query"]["bool"]
    return query["bool"]


def _seed(db: Database, paths: AppPaths, *, item_id: str = "item_a", v2: bool = True) -> dict:
    db.upsert_creator(
        {
            "creator_id": "creator_a",
            "source_type": "test_creator",
            "canonical_key": "creator:a",
            "display_name": "Ariston",
            "source_url": "",
            "source_native": {},
            "created_at": _now(),
            "updated_at": _now(),
        }
    )
    db.upsert_item(
        {
            "item_id": item_id,
            "source_type": "zsxq_pdf_document",
            "canonical_key": f"item:{item_id}",
            "source_url": "https://example.com",
            "title": "Weekly",
            "creator_id": "creator_a",
            "source_published_at": _now(),
            "source_published_at_raw": _now(),
            "source_timezone": "Asia/Shanghai",
            "ingested_at": _now(),
            "group_key": None,
            "group_title": "group",
            "sequence_no": None,
            "variant_label": None,
            "source_native": {},
            "status": "ready",
            "updated_at": _now(),
        }
    )
    note_json = (
        {
            "schema_version": 3,
            "creator": "Ariston",
            "title": "Weekly",
            "canonical_title": "Weekly",
            "source_type": "zsxq_pdf_document",
            "source_url": "https://example.com",
            "published_at": _now(),
            "generated_at": _now(),
            "series": [{"id": "weekly_wrap", "name": "WEEKLY WRAP", "organization_name": "地平线"}],
            "organizations": ["地平线"],
            "source_shape": "roundup",
            "coverage_density": "broad",
            "time_sensitivity": "high",
            "doc_description": "周报描述",
            "doc_summary": "周报总结",
            "primary_topics": ["石油"],
            "secondary_topics": [],
            "canonical_terms": ["原油"],
            "surface_terms": ["石油"],
            "topic_cards": [
                {
                    "topic": "石油",
                    "types": ["viewpoint"],
                    "summary": "石油观点",
                    "details": ["供需改善但地缘风险仍高。"],
                    "tables": [
                        {
                            "title": "原油库存变化",
                            "columns": ["项目", "变化"],
                            "rows": [["库存", "下降"], ["供应", "偏紧"], ["需求", "稳定"]],
                            "notes": "",
                        }
                    ],
                    "canonical_terms": ["原油"],
                    "surface_terms": ["石油"],
                    "instruments": ["原油"],
                    "entities": [],
                    "time_horizon": "",
                    "evidence_refs": [],
                },
                {
                    "topic": "黄金",
                    "types": ["risk", "prediction"],
                    "summary": "黄金观点",
                    "details": ["实际利率下行会提高黄金吸引力。"],
                    "canonical_terms": ["黄金"],
                    "surface_terms": ["金"],
                    "instruments": ["黄金"],
                    "entities": [],
                    "time_horizon": "",
                    "evidence_refs": [],
                },
            ],
            "quality_flags": [],
        }
        if v2
        else {"summary_bullets": ["old"]}
    )
    db.upsert_normalized_note(
        {
            "note_id": f"note:{item_id}",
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


class ElasticsearchTests(unittest.TestCase):
    def test_elasticsearch_connection_check_accepts_missing_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            response = MagicMock(status_code=404, text="")
            with patch("personal_kb.retrieval.clients.httpx.get", return_value=response) as get_mock:
                result = ElasticsearchClient(settings=_settings(Path(tmp))).check_connection()

        self.assertTrue(result["ok"])
        self.assertEqual(result["status_code"], 404)
        get_mock.assert_called_once()

    def test_elasticsearch_connection_check_reports_unavailable_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            response = MagicMock(status_code=502, text="Bad Gateway")
            with patch("personal_kb.retrieval.clients.httpx.get", return_value=response):
                result = ElasticsearchClient(settings=_settings(Path(tmp))).check_connection()

        self.assertFalse(result["ok"])
        self.assertEqual(result["status_code"], 502)
        self.assertEqual(result["error_text"], "Bad Gateway")

    def test_index_body_uses_configured_text_analyzer(self) -> None:
        body = _index_body(text_analyzer="smartcn", embedding_dimension=1024)
        properties = body["mappings"]["properties"]
        self.assertEqual(properties["topic"]["analyzer"], "smartcn")
        self.assertEqual(properties["summary"]["search_analyzer"], "smartcn")
        self.assertEqual(properties["details"]["analyzer"], "smartcn")
        self.assertEqual(properties["embedding"], {"type": "dense_vector", "dims": 1024, "index": True, "similarity": "cosine"})

    def test_embedding_client_keeps_usage_from_provider_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _settings(root).__class__(
                **{
                    **_settings(root).__dict__,
                    "embedding_api_key": "embedding-key",
                    "embedding_batch_size": 2,
                }
            )
            response = MagicMock()
            response.raise_for_status.return_value = None
            response.json.return_value = {
                "data": [{"index": 0, "embedding": [0.1] * 1024}],
                "usage": {"input_tokens": 7, "total_tokens": 7},
            }
            with patch("personal_kb.retrieval.clients.httpx.post", return_value=response):
                vectors = DashScopeEmbeddingClient(settings=settings).embed_texts(["大豆观点"])

        self.assertEqual(len(vectors), 1)
        client = DashScopeEmbeddingClient(settings=settings)
        with patch("personal_kb.retrieval.clients.httpx.post", return_value=response):
            client.embed_texts(["大豆观点"])
        self.assertEqual(client.last_usage["prompt_tokens"], 7)
        self.assertEqual(client.last_usage["completion_tokens"], 0)
        self.assertEqual(client.last_usage["total_tokens"], 7)

    def test_document_builder_emits_one_doc_per_topic_card_without_raw_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                (item_paths(paths, "item_a").extracted_dir / "transcript.txt").write_text("raw transcript should not leak", encoding="utf-8")
                docs = ElasticsearchDocumentBuilder(db=db).build(item)
                self.assertEqual(len(docs), 2)
                self.assertEqual(docs[0].id, "item_a::card::1")
                self.assertEqual(docs[0].payload["series_ids"], ["weekly_wrap"])
                self.assertEqual(docs[0].payload["organizations"], ["地平线"])
                self.assertIn("石油观点", docs[0].payload["search_text"])
                self.assertIn("原油库存变化", docs[0].payload["tables_text"])
                self.assertNotIn("供需改善但地缘风险仍高", docs[0].embedding_text)
                self.assertNotIn("raw transcript should not leak", str(docs[0].payload))
            finally:
                db.close()

    def test_document_builder_skips_v1_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths, item_id="item_old", v2=False)
                self.assertEqual(ElasticsearchDocumentBuilder(db=db).build(item), [])
            finally:
                db.close()

    def test_index_deletes_stale_docs_when_note_is_not_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths, item_id="item_old", v2=False)
                settings = _settings(root)
                db.upsert_item_index_status(
                    {
                        "item_id": "item_old",
                        "backend": "elasticsearch",
                        "status": "succeeded",
                        "indexed_at": _now(),
                        "note_updated_at": _now(),
                        "document_count": 2,
                        "error_text": None,
                        "updated_at": _now(),
                    }
                )
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    client.delete_items.return_value = {"deleted": 2}
                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items([item])

                    self.assertEqual(result[0]["status"], "skipped")
                    self.assertEqual(result[0]["reason"], "missing_supported_normalized_note")
                    self.assertEqual(result[0]["deleted_stale_documents"], 2)
                    client.delete_items.assert_called_once_with(["item_old"])
                    embedding_cls.return_value.embed_texts.assert_not_called()
                    self.assertIsNone(db.get_item_index_status("item_old"))
            finally:
                db.close()

    def test_index_replaces_old_item_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                settings = _settings(root)
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    embedding_cls.return_value.embed_texts.return_value = [[0.1] * 1024, [0.2] * 1024]
                    embedding_cls.return_value.last_usage = {"prompt_tokens": 12, "completion_tokens": 0, "total_tokens": 12}
                    embedding_cls.return_value.last_usage_events = [{"usage": {"prompt_tokens": 12, "total_tokens": 12}}]
                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items([item])
                    self.assertEqual(result[0]["status"], "indexed")
                    self.assertEqual(result[0]["embedding_usage"]["total_tokens"], 12)
                    index_status = db.get_item_index_status("item_a")
                    self.assertEqual(index_status["status"], "succeeded")
                    self.assertEqual(index_status["document_count"], 2)
                    self.assertEqual(index_status["note_updated_at"], _now())
                    events = db.list_llm_usage_events(scope_type="item", scope_id="item_a", operation="embedding_index")
                    self.assertEqual(len(events), 1)
                    self.assertEqual(events[0]["model"], settings.embedding_model)
                    self.assertEqual(events[0]["usage_json"]["total_tokens"], 12)
                    client.ensure_index.assert_called_once()
                    client.delete_items.assert_not_called()
                    client.delete_documents.assert_not_called()
                    self.assertEqual(client.index_document.call_count, 2)
                    first_doc = client.index_document.call_args_list[0].args[0]
                    self.assertEqual(len(first_doc.payload["embedding"]), 1024)
            finally:
                db.close()

    def test_index_skips_current_item_docs_without_embedding_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                settings = _settings(root)
                existing_docs = ElasticsearchDocumentBuilder(db=db).build(item)
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    client.get_item_documents.return_value = [
                        {
                            "_id": document.id,
                            "_source": {
                                **document.payload,
                                EMBEDDING_SPACE_FIELD: EmbeddingSpace.from_settings(settings).id,
                            },
                            "fields": {"embedding": [[0.1] * 1024]},
                        }
                        for document in existing_docs
                    ]
                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items([item])
                    self.assertEqual(result[0], {"item_id": "item_a", "status": "skipped", "reason": "already_indexed", "documents": 2})
                    self.assertEqual(db.get_item_index_status("item_a")["status"], "succeeded")
                    client.ensure_index.assert_called_once()
                    client.get_item_documents.assert_called_once_with("item_a")
                    embedding_cls.return_value.embed_texts.assert_not_called()
                    client.delete_items.assert_not_called()
                    client.index_document.assert_not_called()
            finally:
                db.close()

    def test_index_rebuilds_current_item_docs_when_embedding_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                settings = _settings(root)
                existing_docs = ElasticsearchDocumentBuilder(db=db).build(item)
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    client.get_item_documents.return_value = [
                        {"_id": document.id, "_source": dict(document.payload)} for document in existing_docs
                    ]
                    embedding_cls.return_value.embed_texts.return_value = [[0.1] * 1024, [0.2] * 1024]
                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items([item])
                    self.assertEqual(result[0]["status"], "indexed")
                    embedding_cls.return_value.embed_texts.assert_called_once()
                    client.delete_items.assert_not_called()
                    self.assertEqual(client.index_document.call_count, 2)
            finally:
                db.close()

    def test_index_deletes_only_stale_docs_after_successful_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                settings = _settings(root)
                current_docs = ElasticsearchDocumentBuilder(db=db).build(item)
                stale_doc = {"_id": "item_a::card::3", "_source": {"item_id": "item_a", "card_index": 3}}
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    client.get_item_documents.return_value = [
                        {"_id": document.id, "_source": dict(document.payload)} for document in current_docs
                    ] + [stale_doc]
                    embedding_cls.return_value.embed_texts.return_value = [[0.1] * 1024, [0.2] * 1024]
                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items([item])

                    self.assertEqual(result[0]["status"], "indexed")
                    self.assertEqual(client.index_document.call_count, 2)
                    client.delete_documents.assert_called_once_with(["item_a::card::3"])
                    client.delete_items.assert_not_called()
            finally:
                db.close()

    def test_index_failure_keeps_existing_docs_until_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                settings = _settings(root)
                existing_docs = ElasticsearchDocumentBuilder(db=db).build(item)
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    client.get_item_documents.return_value = [
                        {"_id": document.id, "_source": dict(document.payload)} for document in existing_docs
                    ] + [{"_id": "item_a::card::3", "_source": {"item_id": "item_a", "card_index": 3}}]
                    client.index_document.side_effect = RuntimeError("es write failed")
                    embedding_cls.return_value.embed_texts.return_value = [[0.1] * 1024, [0.2] * 1024]

                    with self.assertRaises(RuntimeError):
                        ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items([item])

                    client.delete_documents.assert_not_called()
                    client.delete_items.assert_not_called()
            finally:
                db.close()

    def test_index_batch_submits_embedding_batch_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths, item_id="item_batch")
                settings = _settings(root).__class__(
                    **{
                        **_settings(root).__dict__,
                        "embedding_api_key": "embedding-key",
                        "embedding_model": "text-embedding-v4",
                    }
                )
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    client = client_cls.return_value
                    client.get_item_documents.return_value = []
                    client.get_current_index_uuid.return_value = "test-index-uuid"
                    embedding = embedding_cls.return_value
                    embedding.upload_batch_file.return_value = "file_input"
                    embedding.create_embedding_batch.return_value = {"id": "batch_embed", "status": "validating"}

                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items_batch([item])

                    self.assertEqual(result[-1]["item_id"], "item_batch")
                    self.assertEqual(result[-1]["status"], "submitted")
                    self.assertEqual(result[-1]["batch_id"], "batch_embed")
                    embedding.upload_batch_file.assert_called_once()
                    request_file = embedding.upload_batch_file.call_args.args[0]
                    rows = [json.loads(line) for line in request_file.read_text(encoding="utf-8").splitlines() if line.strip()]
                    self.assertEqual(len(rows), 2)
                    self.assertEqual({row["url"] for row in rows}, {"/v1/embeddings"})
                    self.assertEqual(rows[0]["body"]["model"], "text-embedding-v4")
                    self.assertEqual(rows[0]["body"]["dimensions"], 1024)
                    status = db.get_item_index_status("item_batch")
                    self.assertEqual(status["status"], "submitted")
                    self.assertEqual(status["document_count"], 2)
                    manifests = sorted((paths.tool_cache_dir / "index_batches" / "pending").glob("*.json"))
                    self.assertEqual(len(manifests), 1)
                    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
                    self.assertEqual(manifest["stage"], "embedding_index")
                    self.assertEqual(manifest["batch_id"], "batch_embed")
                    self.assertEqual(manifest["embedding_space"], EmbeddingSpace.from_settings(settings).metadata())
                    self.assertEqual(manifest["es_target"]["index_uuid"], "test-index-uuid")
                    self.assertEqual(len(manifest["documents"]), 2)
            finally:
                db.close()

    def test_index_batch_collects_embeddings_and_writes_es_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths, item_id="item_collect")
                settings = _settings(root).__class__(
                    **{
                        **_settings(root).__dict__,
                        "embedding_api_key": "embedding-key",
                    }
                )
                documents = ElasticsearchDocumentBuilder(db=db).build(item)
                manifest = {
                    "schema_version": 2,
                    "stage": "embedding_index",
                    "batch_id": "batch_done",
                    "embedding_space": EmbeddingSpace.from_settings(settings).metadata(),
                    "es_target": {
                        "endpoint_id": endpoint_identity(settings.es_url),
                        "index": settings.es_index,
                        "index_uuid": "test-index-uuid",
                    },
                    "items": [
                        {
                            "item_id": "item_collect",
                            "note_updated_at": db.get_normalized_note("item_collect")["updated_at"],
                            "index_generation": 0,
                            "document_count": len(documents),
                            "existing_document_ids": ["stale_doc"],
                        }
                    ],
                    "documents": [
                        {
                            "custom_id": f"{document.id}::embedding",
                            "item_id": document.item_id,
                            "document_id": document.id,
                            "payload": document.payload,
                            "embedding_text": document.embedding_text,
                        }
                        for document in documents
                    ],
                }
                pending = paths.tool_cache_dir / "index_batches" / "pending"
                pending.mkdir(parents=True)
                write_json(pending / "batch_done.json", manifest)
                output_rows = [
                    {
                        "custom_id": f"{document.id}::embedding",
                        "response": {
                            "status_code": 200,
                            "body": {
                                "data": [{"index": 0, "embedding": [index / 10] * 1024}],
                                "usage": {"input_tokens": 11 + index, "total_tokens": 11 + index},
                            },
                        },
                    }
                    for index, document in enumerate(documents, start=1)
                ]
                with patch("personal_kb.retrieval.indexing.ElasticsearchClient") as client_cls, patch(
                    "personal_kb.retrieval.indexing.DashScopeEmbeddingClient"
                ) as embedding_cls:
                    embedding = embedding_cls.return_value
                    embedding.get_batch.return_value = {"id": "batch_done", "status": "completed", "output_file_id": "file_output"}
                    embedding.download_file_text.return_value = "\n".join(json.dumps(row) for row in output_rows)
                    client = client_cls.return_value
                    client.get_current_index_uuid.return_value = "test-index-uuid"
                    client.delete_documents.return_value = {"deleted": 1}

                    result = ElasticsearchIndexService(paths=paths, settings=settings, db=db).index_items_batch([], collect_only=True)

                    self.assertEqual(result[0]["item_id"], "item_collect")
                    self.assertEqual(result[0]["status"], "indexed")
                    self.assertEqual(result[0]["documents"], 2)
                    self.assertEqual(client.index_document.call_count, 2)
                    client.delete_documents.assert_called_once_with(["stale_doc"])
                    self.assertEqual(db.get_item_index_status("item_collect")["status"], "succeeded")
                    usage_events = db.list_llm_usage_events(scope_type="item", scope_id="item_collect", operation="embedding_index")
                    self.assertTrue(any(event["operation"] == "embedding_index" for event in usage_events))
                    self.assertFalse((pending / "batch_done.json").exists())
                    self.assertTrue((paths.tool_cache_dir / "index_batches" / "completed" / "batch_done.json").exists())
            finally:
                db.close()

    def test_retrieve_builds_es_filters_and_soft_focus_boost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                _seed(db, paths)
                settings = _settings(root)
                artifact = SimpleNamespace(
                    validated_schema={
                        "mode": "topic_summary",
                        "creators": ["Ariston"],
                        "organizations": ["地平线"],
                        "time_range": {"preset": None, "gte": "2026-04-01T00:00:00+08:00", "lte": None},
                        "source_types": ["zsxq_pdf_document"],
                        "series": ["weekly_wrap"],
                        "topics": ["石油"],
                        "focus_types": ["viewpoint"],
                        "sort": [{"field": "published_at", "order": "desc"}],
                        "limit_items": None,
                    },
                    catalog={},
                    to_dict=lambda: {"validated_schema": "ok"},
                )
                raw = {
                    "hits": {
                        "hits": [
                            {
                                "_score": 9.0,
                                "_source": {
                                    "item_id": "item_a",
                                    "card_index": 1,
                                    "topic": "石油",
                                    "canonical_title": "Weekly",
                                    "creator": "Ariston",
                                    "published_at": _now(),
                                    "series_names": ["WEEKLY WRAP"],
                                    "source_url": "https://example.com",
                                    "summary": "石油观点",
                                    "details": ["供需"],
                                    "organizations": ["地平线"],
                                    "source_type": "zsxq_pdf_document",
                                    "types": ["viewpoint"],
                                    "canonical_terms": ["原油"],
                                    "surface_terms": ["石油"],
                                },
                                "highlight": {"summary": ["<em>石油</em>观点"]},
                            }
                        ]
                    }
                }
                with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls, patch(
                    "personal_kb.retrieval.search.ElasticsearchClient"
                ) as client_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                    "personal_kb.retrieval.search.DashScopeRerankClient"
                ) as rerank_cls:
                    parser_cls.return_value.parse.return_value = artifact
                    embedding_cls.return_value.embed_query.return_value = [0.1] * 1024
                    embedding_cls.return_value.last_usage = {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}
                    embedding_cls.return_value.last_usage_events = [{"usage": {"prompt_tokens": 3, "total_tokens": 3}}]
                    rerank_cls.return_value.rerank.return_value = {"output": {"results": [{"index": 0, "relevance_score": 0.9}]}}
                    client_cls.return_value.search = MagicMock(side_effect=[raw, raw])
                    result = ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db).retrieve("地平线石油")
                    request = result["retrieval_plan"]["bm25_request"]
                    filters = _query_bool(request)["filter"]
                    self.assertIn(
                        {
                            "bool": {
                                "should": [
                                    {"terms": {"creator": ["Ariston"]}},
                                    {"terms": {"organizations": ["地平线"]}},
                                ],
                                "minimum_should_match": 1,
                            }
                        },
                        filters,
                    )
                    self.assertIn({"terms": {"series_ids": ["weekly_wrap"]}}, filters)
                    self.assertEqual(_query_bool(request)["should"], [{"terms": {"types": ["viewpoint"], "boost": 1.5}}])
                    self.assertEqual(request["sort"][0], {"published_at_ts": {"order": "desc", "missing": "_last"}})
                    self.assertEqual(request["sort"][1], {"_score": {"order": "desc"}})
                    self.assertEqual(result["hits"][0]["item_id"], "item_a")
                    self.assertEqual(result["grouped_hits"][0]["cards"][0]["topic"], "石油")
                    self.assertEqual(result["answerability"]["status"], "ok")
                    self.assertEqual(result["retrieval_plan"]["engine"], "elasticsearch_hybrid")
                    self.assertEqual(result["retrieval_plan"]["embedding_usage"]["total_tokens"], 3)
                    events = db.list_llm_usage_events(operation="embedding_query")
                    self.assertEqual(len(events), 1)
                    self.assertEqual(events[0]["usage_json"]["total_tokens"], 3)
                    self.assertEqual(result["rerank_raw_response"]["output"]["results"][0]["relevance_score"], 0.9)
            finally:
                db.close()

    def test_retrieve_falls_back_to_rrf_when_rerank_is_forbidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                _seed(db, paths)
                settings = _settings(root)
                artifact = SimpleNamespace(
                    validated_schema={
                        "mode": "topic_summary",
                        "creators": [],
                        "organizations": [],
                        "time_range": {},
                        "source_types": [],
                        "series": [],
                        "topics": ["石油"],
                        "focus_types": [],
                        "sort": [{"field": "relevance", "order": "desc"}],
                        "limit_items": None,
                    },
                    catalog={},
                    to_dict=lambda: {},
                )
                raw = {
                    "hits": {
                        "hits": [
                            {
                                "_id": "item_a::card::1",
                                "_score": 9.0,
                                "_source": {
                                    "item_id": "item_a",
                                    "card_index": 1,
                                    "topic": "石油",
                                    "canonical_title": "Weekly",
                                    "creator": "Ariston",
                                    "published_at": _now(),
                                    "summary": "石油观点",
                                    "details": ["供需"],
                                    "canonical_terms": ["原油"],
                                    "surface_terms": ["石油"],
                                },
                            }
                        ]
                    }
                }
                request = httpx.Request("POST", settings.rerank_url)
                response = httpx.Response(403, request=request)
                forbidden = httpx.HTTPStatusError(
                    "rerank forbidden",
                    request=request,
                    response=response,
                )
                with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls, patch(
                    "personal_kb.retrieval.search.ElasticsearchClient"
                ) as client_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                    "personal_kb.retrieval.search.DashScopeRerankClient"
                ) as rerank_cls:
                    parser_cls.return_value.parse.return_value = artifact
                    embedding_cls.return_value.embed_query.return_value = [0.1] * 1024
                    embedding_cls.return_value.last_usage = {}
                    embedding_cls.return_value.last_usage_events = []
                    rerank_cls.return_value.rerank.side_effect = forbidden
                    client_cls.return_value.search = MagicMock(side_effect=[raw, raw])

                    result = ElasticsearchRetrievalService(
                        root=root,
                        paths=paths,
                        settings=settings,
                        db=db,
                    ).retrieve("石油")

                self.assertEqual(result["hits"][0]["item_id"], "item_a")
                self.assertEqual(result["hits"][0]["ranking_source"], "rrf_fallback")
                self.assertEqual(result["retrieval_plan"]["rerank_status"], "degraded")
                self.assertEqual(result["rerank_raw_response"]["status_code"], 403)
                self.assertEqual(result["answerability"]["status"], "ok")
            finally:
                db.close()

    def test_retrieve_expands_creator_aliases_from_parser_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = _settings(root)
                artifact = SimpleNamespace(
                    validated_schema={
                        "mode": "topic_summary",
                        "creators": ["之亦"],
                        "organizations": [],
                        "time_range": {},
                        "source_types": ["bilibili_video"],
                        "series": [],
                        "topics": ["大豆"],
                        "focus_types": [],
                        "sort": [{"field": "relevance", "order": "desc"}],
                        "limit_items": None,
                    },
                    catalog={
                        "creators_catalog": [
                            {
                                "display_name": "之亦",
                                "aliases": ["之亦Alva"],
                                "source_types": ["bilibili_video", "xiaohongshu_live_replay"],
                            }
                        ]
                    },
                    to_dict=lambda: {},
                )
                with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls, patch(
                    "personal_kb.retrieval.search.ElasticsearchClient"
                ) as client_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                    "personal_kb.retrieval.search.DashScopeRerankClient"
                ) as rerank_cls:
                    parser_cls.return_value.parse.return_value = artifact
                    embedding_cls.return_value.embed_query.return_value = [0.1] * 1024
                    rerank_cls.return_value.rerank.return_value = {"output": {"results": []}}
                    client_cls.return_value.search.return_value = {"hits": {"hits": []}}
                    ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db).retrieve("之亦大豆")
                    request = client_cls.return_value.search.call_args_list[0].args[0]
                    self.assertIn({"terms": {"creator": ["之亦", "之亦Alva"]}}, _query_bool(request)["filter"])
            finally:
                db.close()

    def test_recent_preset_adds_45_day_hard_filter_and_15_day_decay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = _settings(root)
                artifact = SimpleNamespace(
                    validated_schema={
                        "mode": "topic_summary",
                        "creators": ["之亦"],
                        "organizations": [],
                        "time_range": {"preset": "recent", "gte": None, "lte": None},
                        "source_types": [],
                        "series": [],
                        "primary_topics": ["明泰铝业"],
                        "secondary_topics": [],
                        "intent_terms": ["观点"],
                        "topics": ["明泰铝业", "观点"],
                        "focus_types": [],
                        "sort": [{"field": "relevance", "order": "desc"}],
                        "limit_items": None,
                    },
                    catalog={},
                    to_dict=lambda: {},
                )
                with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls, patch(
                    "personal_kb.retrieval.search.ElasticsearchClient"
                ) as client_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                    "personal_kb.retrieval.search.DashScopeRerankClient"
                ) as rerank_cls:
                    parser_cls.return_value.parse.return_value = artifact
                    embedding_cls.return_value.embed_query.return_value = [0.1] * 1024
                    rerank_cls.return_value.rerank.return_value = {"output": {"results": []}}
                    client_cls.return_value.search.return_value = {"hits": {"hits": []}}
                    ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db).retrieve("之亦最近怎么看明泰铝业")
                    request = client_cls.return_value.search.call_args_list[0].args[0]
                    filters = _query_bool(request)["filter"]
                    self.assertIn(
                        {"range": {"published_at": {"gte": "now-45d/d", "lte": "now", "time_zone": "Asia/Shanghai"}}},
                        filters,
                    )
                    function_score = request["query"]["function_score"]
                    self.assertEqual(
                        function_score["functions"][0]["gauss"]["published_at"],
                        {"origin": "now", "scale": "15d", "decay": 0.5},
                    )
            finally:
                db.close()

    def test_group_by_item_respects_published_at_first_sort_without_specific_topic(self) -> None:
        canonical = CanonicalQuery.from_dict(
            {
                "mode": "item_summary",
                "time_range": {"preset": "latest", "gte": None, "lte": None},
                "intent_terms": ["观点"],
                "sort": [{"field": "published_at", "order": "desc"}],
                "limit_items": 1,
            }
        )
        hits = [
            {
                "item_id": "old",
                "title": "old",
                "score": 0.99,
                "published_at": "2026-04-12T00:00:00+08:00",
                "published_at_ts": 1775923200,
            },
            {
                "item_id": "new",
                "title": "new",
                "score": 0.10,
                "published_at": "2026-04-26T00:00:00+08:00",
                "published_at_ts": 1777132800,
            },
        ]
        grouped = group_by_item(hits, canonical=canonical, limit=2)
        self.assertEqual([row["item_id"] for row in grouped], ["new", "old"])

    def test_group_by_item_card_cap_is_configurable(self) -> None:
        canonical = CanonicalQuery.from_dict(
            {
                "mode": "topic_summary",
                "sort": [{"field": "relevance", "order": "desc"}],
            }
        )
        hits = [
            {
                "item_id": "item_a",
                "card_index": index,
                "score": float(10 - index),
                "published_at_ts": 100,
                "metadata": {},
            }
            for index in range(1, 7)
        ]

        self.assertEqual(len(group_by_item(hits, canonical=canonical, limit=1)[0]["cards"]), 3)
        self.assertEqual(len(group_by_item(hits, canonical=canonical, limit=1, max_cards_per_item=6)[0]["cards"]), 6)

    def test_vector_candidate_request_uses_same_schema_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = _settings(root)
                service = ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db)
                canonical = CanonicalQuery.from_dict(
                    {
                        "mode": "topic_summary",
                        "creators": ["之亦"],
                        "organizations": ["地平线"],
                        "time_range": {"preset": "recent", "gte": None, "lte": None},
                        "source_types": ["xiaohongshu_live_replay"],
                        "series": ["zhiyi_weekly_meeting"],
                        "topics": ["大豆"],
                        "sort": [],
                    }
                )
                request = service._build_schema_filtered_candidate_request(
                    canonical=canonical,
                    catalog={
                        "creators_catalog": [
                            {
                                "display_name": "之亦",
                                "aliases": ["之亦Alva"],
                            }
                        ]
                    },
                    size=30,
                )
                filters = request["query"]["bool"]["filter"]
                self.assertEqual(request["size"], 30)
                self.assertIn(
                    {
                        "bool": {
                            "should": [
                                {"terms": {"creator": ["之亦", "之亦Alva"]}},
                                {"terms": {"organizations": ["地平线"]}},
                            ],
                            "minimum_should_match": 1,
                        }
                    },
                    filters,
                )
                self.assertIn({"terms": {"source_type": ["xiaohongshu_live_replay"]}}, filters)
                self.assertIn({"terms": {"series_ids": ["zhiyi_weekly_meeting"]}}, filters)
                self.assertIn(
                    {"range": {"published_at": {"gte": "now-45d/d", "lte": "now", "time_zone": "Asia/Shanghai"}}},
                    filters,
                )
            finally:
                db.close()

    def test_calendar_time_presets_add_hard_date_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = _settings(root)
                service = ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db)
                expected = {
                    "yesterday": {"gte": "now-1d/d", "lt": "now/d"},
                    "last_week": {"gte": "now-1w/w", "lt": "now/w"},
                    "this_week": {"gte": "now/w", "lte": "now"},
                    "this_month": {"gte": "now/M", "lte": "now"},
                }
                for preset, bounds in expected.items():
                    canonical = CanonicalQuery.from_dict(
                        {
                            "mode": "discover_recent",
                            "time_range": {"preset": preset, "gte": None, "lte": None},
                            "sort": [],
                        }
                    )
                    request = service._build_schema_filtered_candidate_request(canonical=canonical, catalog={}, size=30)
                    filter_clause = {"range": {"published_at": {**bounds, "time_zone": "Asia/Shanghai"}}}
                    self.assertIn(filter_clause, request["query"]["bool"]["filter"])
            finally:
                db.close()

    def test_retrieve_does_not_use_topic_keyword_lists_for_answerability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                _seed(db, paths)
                settings = _settings(root)
                artifact = SimpleNamespace(
                    validated_schema={
                        "mode": "topic_summary",
                        "creators": [],
                        "organizations": [],
                        "time_range": {},
                        "source_types": [],
                        "series": [],
                        "topics": ["可可", "咖啡"],
                        "focus_types": [],
                        "sort": [{"field": "relevance", "order": "desc"}],
                        "limit_items": None,
                    },
                    catalog={},
                    to_dict=lambda: {},
                )
                raw = {
                    "hits": {
                        "total": {"value": 1},
                        "hits": [
                            {
                                "_score": 1.0,
                                "_source": {
                                    "item_id": "item_a",
                                    "card_index": 1,
                                    "topic": "黄金",
                                    "canonical_title": "Gold",
                                    "creator": "Ariston",
                                    "published_at": _now(),
                                    "published_at_ts": 1774972800,
                                    "series_names": [],
                                    "source_url": "https://example.com",
                                    "summary": "黄金观点",
                                    "details": ["黄金风险收益比"],
                                    "organizations": [],
                                    "source_type": "zsxq_pdf_document",
                                    "types": ["viewpoint"],
                                    "canonical_terms": ["黄金"],
                                    "surface_terms": [],
                                },
                            }
                        ],
                    }
                }
                with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls, patch(
                    "personal_kb.retrieval.search.ElasticsearchClient"
                ) as client_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                    "personal_kb.retrieval.search.DashScopeRerankClient"
                ) as rerank_cls:
                    parser_cls.return_value.parse.return_value = artifact
                    embedding_cls.return_value.embed_query.return_value = [0.1] * 1024
                    rerank_cls.return_value.rerank.return_value = {"output": {"results": [{"index": 0, "relevance_score": 0.7}]}}
                    client_cls.return_value.search = MagicMock(side_effect=[raw, raw])
                    result = ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db).retrieve("有没有可可咖啡观点")
                    self.assertEqual(result["answerability"]["status"], "ok")
                    self.assertEqual(result["answerability"]["reasons"], [])
                    self.assertEqual(result["answerability"]["specific_topics"], [])
            finally:
                db.close()

    def test_retrieve_uses_raw_query_when_topics_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                settings = _settings(root)
                artifact = SimpleNamespace(
                    validated_schema={
                        "mode": "topic_summary",
                        "creators": [],
                        "organizations": [],
                        "time_range": {},
                        "source_types": [],
                        "series": [],
                        "topics": [],
                        "focus_types": [],
                        "sort": [],
                        "limit_items": None,
                    },
                    catalog={},
                    to_dict=lambda: {},
                )
                with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls, patch(
                    "personal_kb.retrieval.search.ElasticsearchClient"
                ) as client_cls, patch("personal_kb.retrieval.search.DashScopeEmbeddingClient") as embedding_cls, patch(
                    "personal_kb.retrieval.search.DashScopeRerankClient"
                ) as rerank_cls:
                    parser_cls.return_value.parse.return_value = artifact
                    embedding_cls.return_value.embed_query.return_value = [0.1] * 1024
                    rerank_cls.return_value.rerank.return_value = {"output": {"results": []}}
                    client_cls.return_value.search.return_value = {"hits": {"hits": []}}
                    ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db).retrieve("原始问题")
                    request = client_cls.return_value.search.call_args_list[0].args[0]
                    self.assertEqual(_query_bool(request)["must"][0]["multi_match"]["query"], "原始问题")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
