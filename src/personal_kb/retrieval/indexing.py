from __future__ import annotations

from typing import Any

from ..config import AppPaths, Settings
from ..db import Database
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
            documents = self.builder.build(item)
            if not documents:
                results.append({"item_id": item_id, "status": "skipped", "reason": "missing_supported_normalized_note"})
                continue
            existing_hits = [] if recreate else client.get_item_documents(item_id)
            if not isinstance(existing_hits, list):
                existing_hits = []
            if not recreate and self._item_documents_are_current(existing_hits=existing_hits, documents=documents):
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
            results.append(
                {
                    "item_id": item_id,
                    "status": "indexed",
                    "documents": indexed,
                    "deleted_stale_documents": delete_result.get("deleted", 0),
                }
            )
        return results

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
            return {"status": "deleted", "scope": "all"}
        item_ids = [str(item["item_id"]) for item in items or []]
        result = client.delete_items(item_ids)
        return {"status": "deleted", "item_ids": item_ids, "result": result}
