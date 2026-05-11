from __future__ import annotations

from typing import Any

from ..config import AppPaths, Settings
from ..db import Database
from ..storage import stable_id
from ..utils import utc_now_iso
from .clients import DashScopeEmbeddingClient, ElasticsearchClient
from .documents import ElasticsearchDocumentBuilder, ElasticsearchTopicCardDocument


class ElasticsearchIndexService:
    def __init__(self, *, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.paths = paths
        self.settings = settings
        self.db = db
        self.builder = ElasticsearchDocumentBuilder(db=db)
        self.embedding_client = DashScopeEmbeddingClient(settings=settings)

    def index_items(self, items: list[dict[str, Any]], *, recreate: bool = False) -> list[dict[str, Any]]:
        client = ElasticsearchClient(settings=self.settings)
        if recreate:
            client.recreate_index()
        else:
            client.ensure_index()
        results: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            note = self.db.get_normalized_note(item_id)
            try:
                documents = self.builder.build(item)
                if not documents:
                    delete_result = client.delete_items([item_id])
                    self.db.delete_item_index_status(item_id)
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "skipped",
                            "reason": "missing_supported_normalized_note",
                            "deleted_stale_documents": delete_result.get("deleted", 0),
                        }
                    )
                    continue
                existing_hits = [] if recreate else client.get_item_documents(item_id)
                if not isinstance(existing_hits, list):
                    existing_hits = []
                if not recreate and self._item_documents_are_current(existing_hits=existing_hits, documents=documents):
                    self._record_index_status(item_id=item_id, status="succeeded", note=note, document_count=len(documents))
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "skipped",
                            "reason": "already_indexed",
                            "documents": len(documents),
                        }
                    )
                    continue
                vectors = self.embedding_client.embed_texts([document.embedding_text for document in documents])
                embedding_usage = getattr(self.embedding_client, "last_usage", {}) or {}
                if not isinstance(embedding_usage, dict):
                    embedding_usage = {}
                embedding_usage_events = getattr(self.embedding_client, "last_usage_events", []) or []
                if not isinstance(embedding_usage_events, list):
                    embedding_usage_events = []
                embedded_documents: list[ElasticsearchTopicCardDocument] = []
                for document, vector in zip(documents, vectors):
                    payload = {**document.payload, "embedding": vector}
                    embedded_documents.append(
                        ElasticsearchTopicCardDocument(
                            id=document.id,
                            item_id=document.item_id,
                            payload=payload,
                            embedding_text=document.embedding_text,
                        )
                    )
                indexed = 0
                for document in embedded_documents:
                    client.index_document(document)
                    indexed += 1
                new_ids = {document.id for document in embedded_documents}
                existing_ids = {str(hit.get("_id") or "") for hit in existing_hits}
                stale_ids = sorted(existing_ids - new_ids)
                delete_result = client.delete_documents(stale_ids) if stale_ids else {"deleted": 0}
                if embedding_usage:
                    self._record_embedding_usage(
                        item_id=item_id,
                        operation="embedding_index",
                        usage=embedding_usage,
                        metadata={
                            "documents": indexed,
                            "batches": embedding_usage_events,
                            "embedding_dimension": self.settings.embedding_dimension,
                        },
                    )
                self._record_index_status(item_id=item_id, status="succeeded", note=note, document_count=indexed)
                result = {
                    "item_id": item_id,
                    "status": "indexed",
                    "documents": indexed,
                    "deleted_stale_documents": delete_result.get("deleted", 0),
                }
                if embedding_usage:
                    result["embedding_usage"] = embedding_usage
                results.append(result)
            except Exception as exc:
                self._record_index_status(item_id=item_id, status="failed", note=note, error_text=str(exc))
                raise
        return results

    def _record_index_status(
        self,
        *,
        item_id: str,
        status: str,
        note: dict[str, Any] | None,
        document_count: int = 0,
        error_text: str | None = None,
    ) -> None:
        now = utc_now_iso()
        self.db.upsert_item_index_status(
            {
                "item_id": item_id,
                "backend": "elasticsearch",
                "status": status,
                "indexed_at": now if status == "succeeded" else None,
                "note_updated_at": (note or {}).get("updated_at"),
                "document_count": int(document_count),
                "error_text": error_text,
                "updated_at": now,
            }
        )

    def _record_embedding_usage(self, *, item_id: str, operation: str, usage: dict[str, Any], metadata: dict[str, Any]) -> None:
        created_at = utc_now_iso()
        self.db.insert_llm_usage_event(
            {
                "event_id": stable_id("usage", f"{operation}:{item_id}:{created_at}", length=32),
                "scope_type": "item",
                "scope_id": item_id,
                "operation": operation,
                "provider": "openai_compatible_embedding",
                "model": self.settings.embedding_model,
                "usage_json": usage,
                "metadata_json": metadata,
                "created_at": created_at,
            }
        )

    def _item_documents_are_current(
        self,
        *,
        existing_hits: list[dict[str, Any]],
        documents: list[ElasticsearchTopicCardDocument],
    ) -> bool:
        if len(existing_hits) != len(documents):
            return False
        existing_by_id = {str(hit.get("_id") or ""): (hit.get("_source") or {}) for hit in existing_hits}
        if set(existing_by_id) != {document.id for document in documents}:
            return False
        for document in documents:
            source = existing_by_id.get(document.id) or {}
            embedding = source.get("embedding")
            if not isinstance(embedding, list) or len(embedding) != int(self.settings.embedding_dimension):
                return False
            for key, value in document.payload.items():
                if source.get(key) != value:
                    return False
        return True

    def delete_items(self, items: list[dict[str, Any]] | None = None, *, delete_all: bool = False) -> dict[str, Any]:
        client = ElasticsearchClient(settings=self.settings)
        if delete_all:
            client.delete_index(ignore_missing=True)
            self.db.clear_item_index_statuses()
            return {"status": "deleted", "scope": "all"}
        item_ids = [str(item["item_id"]) for item in items or []]
        result = client.delete_items(item_ids)
        for item_id in item_ids:
            self.db.delete_item_index_status(item_id)
        return {"status": "deleted", "item_ids": item_ids, "result": result}
