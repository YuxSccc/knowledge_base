from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings
from .documents import ElasticsearchTopicCardDocument


class DashScopeEmbeddingClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings
        self.last_usage: dict[str, int] = {}
        self.last_usage_events: list[dict[str, Any]] = []

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self.settings.embedding_api_key:
            raise RuntimeError("KB_EMBEDDING_API_KEY or KB_LLM_API_KEY is required for hybrid retrieval indexing")
        self.last_usage = {}
        self.last_usage_events = []
        vectors: list[list[float]] = []
        url = f"{self.settings.embedding_base_url.rstrip('/')}/embeddings"
        headers = {
            "Authorization": f"Bearer {self.settings.embedding_api_key}",
            "Content-Type": "application/json",
        }
        batch_size = max(1, min(int(self.settings.embedding_batch_size), 10))
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            response = httpx.post(
                url,
                headers=headers,
                json={
                    "model": self.settings.embedding_model,
                    "input": batch,
                    "dimensions": self.settings.embedding_dimension,
                    "encoding_format": "float",
                },
                timeout=self.settings.embedding_timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
            usage = _normalize_embedding_usage(payload.get("usage") or {})
            if usage:
                self.last_usage_events.append(
                    {
                        "batch_start": start,
                        "batch_size": len(batch),
                        "usage": usage,
                        "raw_usage": payload.get("usage") or {},
                    }
                )
            rows = sorted(payload.get("data") or [], key=lambda row: int(row.get("index", 0)))
            vectors.extend([row["embedding"] for row in rows])
        self.last_usage = _sum_usages([event["usage"] for event in self.last_usage_events])
        if len(vectors) != len(texts):
            raise RuntimeError(f"embedding response count mismatch: expected={len(texts)} actual={len(vectors)}")
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


def _normalize_embedding_usage(raw: dict[str, Any]) -> dict[str, int]:
    if not isinstance(raw, dict) or not raw:
        return {}
    prompt_tokens = _int_token(raw.get("prompt_tokens"))
    if prompt_tokens == 0:
        prompt_tokens = _int_token(raw.get("input_tokens"))
    total_tokens = _int_token(raw.get("total_tokens"))
    if total_tokens == 0:
        total_tokens = prompt_tokens
    completion_tokens = _int_token(raw.get("completion_tokens"))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _sum_usages(usages: list[dict[str, Any]]) -> dict[str, int]:
    total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for usage in usages:
        for key in total:
            total[key] += _int_token(usage.get(key))
    return total


def _int_token(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


class DashScopeRerankClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings

    def rerank(self, *, query: str, documents: list[str]) -> dict[str, Any]:
        if not documents:
            return {"output": {"results": []}, "usage": {}}
        if not self.settings.rerank_api_key:
            raise RuntimeError("KB_RERANK_API_KEY or KB_LLM_API_KEY is required for hybrid retrieval rerank")
        parameters: dict[str, Any] = {
            "top_n": self.settings.rerank_top_n,
            "instruct": self.settings.rerank_instruct,
        }
        if self.settings.rerank_return_documents:
            parameters["return_documents"] = True
        response = httpx.post(
            self.settings.rerank_url,
            headers={
                "Authorization": f"Bearer {self.settings.rerank_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.rerank_model,
                "input": {
                    "query": query,
                    "documents": documents,
                },
                "parameters": parameters,
            },
            timeout=self.settings.rerank_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()


class ElasticsearchClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings
        self.base_url = settings.es_url.rstrip("/")
        self.index = settings.es_index
        self.timeout = settings.es_timeout_seconds
        self.headers = {"Content-Type": "application/json"}
        if settings.es_api_key:
            self.headers["Authorization"] = f"ApiKey {settings.es_api_key}"
        self.auth: tuple[str, str] | None = None
        if settings.es_username or settings.es_password:
            self.auth = (settings.es_username, settings.es_password)

    def ensure_index(self) -> None:
        response = httpx.get(f"{self.base_url}/{self.index}", headers=self.headers, auth=self.auth, timeout=self.timeout)
        if response.status_code == 200:
            payload = response.json()
            properties = ((payload.get(self.index) or {}).get("mappings") or {}).get("properties") or {}
            embedding = properties.get("embedding") or {}
            if embedding.get("type") != "dense_vector" or int(embedding.get("dims") or 0) != int(self.settings.embedding_dimension):
                raise RuntimeError(
                    "Elasticsearch index mapping is missing the current embedding field; "
                    "run `./kb index --recreate` to rebuild the index"
                )
            return
        if response.status_code != 404:
            response.raise_for_status()
        self.create_index()

    def recreate_index(self) -> None:
        self.delete_index(ignore_missing=True)
        self.create_index()

    def create_index(self) -> None:
        response = httpx.put(
            f"{self.base_url}/{self.index}",
            headers=self.headers,
            auth=self.auth,
            json=_index_body(
                text_analyzer=self.settings.es_text_analyzer,
                embedding_dimension=self.settings.embedding_dimension,
            ),
            timeout=self.timeout,
        )
        if response.status_code not in {200, 201}:
            response.raise_for_status()

    def delete_index(self, *, ignore_missing: bool = False) -> None:
        response = httpx.delete(f"{self.base_url}/{self.index}", headers=self.headers, auth=self.auth, timeout=self.timeout)
        if response.status_code == 404 and ignore_missing:
            return
        response.raise_for_status()

    def index_document(self, document: ElasticsearchTopicCardDocument) -> dict[str, Any]:
        response = httpx.put(
            f"{self.base_url}/{self.index}/_doc/{document.id}",
            headers=self.headers,
            auth=self.auth,
            json=document.payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def get_item_documents(self, item_id: str) -> list[dict[str, Any]]:
        response = httpx.post(
            f"{self.base_url}/{self.index}/_search",
            headers=self.headers,
            auth=self.auth,
            json={
                "size": 1000,
                "query": {"term": {"item_id": item_id}},
                "sort": [{"card_index": {"order": "asc"}}],
            },
            timeout=self.timeout,
        )
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return list(((response.json().get("hits") or {}).get("hits") or []))

    def delete_items(self, item_ids: list[str]) -> dict[str, Any]:
        if not item_ids:
            return {"deleted": 0}
        response = httpx.post(
            f"{self.base_url}/{self.index}/_delete_by_query?refresh=true",
            headers=self.headers,
            auth=self.auth,
            json={"query": {"terms": {"item_id": item_ids}}},
            timeout=self.timeout,
        )
        if response.status_code == 404:
            return {"deleted": 0, "reason": "missing_index"}
        response.raise_for_status()
        return response.json()

    def delete_documents(self, document_ids: list[str]) -> dict[str, Any]:
        deleted = 0
        for document_id in document_ids:
            if not document_id:
                continue
            response = httpx.delete(
                f"{self.base_url}/{self.index}/_doc/{quote(document_id, safe='')}",
                headers=self.headers,
                auth=self.auth,
                timeout=self.timeout,
            )
            if response.status_code == 404:
                continue
            response.raise_for_status()
            payload = response.json()
            if payload.get("result") in {"deleted", "not_found"}:
                deleted += 1 if payload.get("result") == "deleted" else 0
        return {"deleted": deleted}

    def search(self, body: dict[str, Any]) -> dict[str, Any]:
        response = httpx.post(
            f"{self.base_url}/{self.index}/_search",
            headers=self.headers,
            auth=self.auth,
            json=body,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()


def _index_body(*, text_analyzer: str = "smartcn", embedding_dimension: int = 1024) -> dict[str, Any]:
    keyword_fields = [
        "item_id",
        "creator",
        "organizations",
        "source_type",
        "series_ids",
        "series_names",
        "source_shape",
        "coverage_density",
        "time_sensitivity",
        "types",
    ]
    text_fields = [
        "title",
        "canonical_title",
        "doc_description",
        "doc_summary",
        "primary_topics",
        "secondary_topics",
        "doc_canonical_terms",
        "doc_surface_terms",
        "topic",
        "summary",
        "details",
        "tables_text",
        "canonical_terms",
        "surface_terms",
        "instruments",
        "entities",
        "time_horizon",
        "evidence_refs",
        "search_text",
    ]
    text_mapping = {"type": "text", "analyzer": text_analyzer, "search_analyzer": text_analyzer}
    properties: dict[str, Any] = {field: {"type": "keyword"} for field in keyword_fields}
    properties.update({field: dict(text_mapping) for field in text_fields})
    properties.update(
        {
            "source_url": {"type": "keyword", "index": False},
            "tables": {"type": "object", "enabled": False},
            "published_at": {"type": "date", "ignore_malformed": True},
            "published_at_ts": {"type": "long"},
            "card_index": {"type": "long"},
            "embedding": {
                "type": "dense_vector",
                "dims": embedding_dimension,
                "index": True,
                "similarity": "cosine",
            },
        }
    )
    return {
        "settings": {
            "number_of_shards": 1,
            "number_of_replicas": 0,
        },
        "mappings": {
            "dynamic": "strict",
            "properties": properties,
        },
    }
