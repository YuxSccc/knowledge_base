from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings
from .documents import ElasticsearchTopicCardDocument
from .embedding_identity import EMBEDDING_SPACE_FIELD, EmbeddingSpace

logger = logging.getLogger(__name__)


class DashScopeEmbeddingClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings
        self.embedding_space = EmbeddingSpace.from_settings(settings)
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
        if any(not self.embedding_space.matches_vector(vector) for vector in vectors):
            raise RuntimeError(f"embedding response dimension mismatch: expected={self.embedding_space.dimension}")
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]

    def upload_batch_file(self, request_file: Path) -> str:
        if not self.settings.embedding_api_key:
            raise RuntimeError("KB_EMBEDDING_API_KEY or KB_LLM_API_KEY is required for embedding batch indexing")
        with request_file.open("rb") as handle:
            response = httpx.post(
                f"{self.api_base_url()}/files",
                headers={"Authorization": f"Bearer {self.settings.embedding_api_key}"},
                data={"purpose": "batch"},
                files={"file": (request_file.name, handle, "application/jsonl")},
                timeout=self.settings.embedding_timeout_seconds,
            )
        response.raise_for_status()
        payload = response.json()
        logger.info("embedding batch upload response=%s", json.dumps(payload, ensure_ascii=False))
        return str(payload["id"])

    def create_embedding_batch(self, input_file_id: str) -> dict[str, Any]:
        if not self.settings.embedding_api_key:
            raise RuntimeError("KB_EMBEDDING_API_KEY or KB_LLM_API_KEY is required for embedding batch indexing")
        response = httpx.post(
            f"{self.api_base_url()}/batches",
            headers={
                "Authorization": f"Bearer {self.settings.embedding_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "input_file_id": input_file_id,
                "endpoint": "/v1/embeddings",
                "completion_window": self.settings.llm_batch_completion_window,
            },
            timeout=self.settings.embedding_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        logger.info("embedding batch create response=%s", json.dumps(payload, ensure_ascii=False))
        return payload

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        if not self.settings.embedding_api_key:
            raise RuntimeError("KB_EMBEDDING_API_KEY or KB_LLM_API_KEY is required for embedding batch indexing")
        response = httpx.get(
            f"{self.api_base_url()}/batches/{batch_id}",
            headers={"Authorization": f"Bearer {self.settings.embedding_api_key}"},
            timeout=self.settings.embedding_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def download_file_text(self, file_id: str) -> str:
        if not self.settings.embedding_api_key:
            raise RuntimeError("KB_EMBEDDING_API_KEY or KB_LLM_API_KEY is required for embedding batch indexing")
        response = httpx.get(
            f"{self.api_base_url()}/files/{file_id}/content",
            headers={"Authorization": f"Bearer {self.settings.embedding_api_key}"},
            timeout=self.settings.embedding_timeout_seconds,
        )
        response.raise_for_status()
        return response.text

    def api_base_url(self) -> str:
        base_url = self.settings.embedding_base_url.rstrip("/")
        if not base_url:
            raise RuntimeError("KB_EMBEDDING_BASE_URL or KB_LLM_BASE_URL is not configured")
        base_url = base_url.replace("://batch.dashscope.aliyuncs.com/", "://dashscope.aliyuncs.com/")
        if base_url.endswith("/embeddings"):
            return base_url[: -len("/embeddings")]
        if base_url.endswith("/v1"):
            return base_url
        return f"{base_url}/v1"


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
        self.embedding_space = EmbeddingSpace.from_settings(settings)
        self.timeout = settings.es_timeout_seconds
        self.headers = {"Content-Type": "application/json"}
        if settings.es_api_key:
            self.headers["Authorization"] = f"ApiKey {settings.es_api_key}"
        self.auth: tuple[str, str] | None = None
        if settings.es_username or settings.es_password:
            self.auth = (settings.es_username, settings.es_password)

    def check_connection(self) -> dict[str, Any]:
        try:
            response = httpx.get(f"{self.base_url}/{self.index}", headers=self.headers, auth=self.auth, timeout=min(self.timeout, 3))
        except Exception as exc:
            return {
                "ok": False,
                "url": self.base_url,
                "index": self.index,
                "error_text": str(exc),
            }
        if response.status_code in {200, 404}:
            return {
                "ok": True,
                "url": self.base_url,
                "index": self.index,
                "status_code": response.status_code,
            }
        return {
            "ok": False,
            "url": self.base_url,
            "index": self.index,
            "status_code": response.status_code,
            "error_text": response.text[:500],
        }

    def _read_index(self) -> dict[str, Any] | None:
        response = httpx.get(f"{self.base_url}/{self.index}", headers=self.headers, auth=self.auth, timeout=self.timeout)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json().get(self.index) or {}

    def _matches_embedding_space(self, index: dict[str, Any]) -> bool:
        mappings = index.get("mappings") or {}
        properties = mappings.get("properties") or {}
        embedding = properties.get("embedding") or {}
        space_id = properties.get(EMBEDDING_SPACE_FIELD) or {}
        return (
            embedding.get("type") == "dense_vector"
            and embedding.get("dims") == self.embedding_space.dimension
            and space_id.get("type") == "keyword"
            and (mappings.get("_meta") or {}).get("embedding_space") == self.embedding_space.metadata()
        )

    def has_current_embedding_space(self) -> bool:
        index = self._read_index()
        return index is not None and self._matches_embedding_space(index)

    def get_current_index_uuid(self) -> str | None:
        index = self._read_index()
        if index is None or not self._matches_embedding_space(index):
            return None
        uuid = ((index.get("settings") or {}).get("index") or {}).get("uuid")
        return uuid if isinstance(uuid, str) and uuid else None

    def ensure_index(self) -> None:
        index = self._read_index()
        if index is None:
            self.create_index()
        elif not self._matches_embedding_space(index):
            raise RuntimeError(
                "Elasticsearch index has a different or unknown embedding space; "
                "run `./kb index --recreate` to rebuild the index or configure a new KB_ES_INDEX"
            )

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
                embedding_dimension=self.embedding_space.dimension,
                embedding_space=self.embedding_space,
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
                "fields": ["embedding"],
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
        result = response.json()
        if result.get("timed_out") or result.get("failures") or result.get("version_conflicts"):
            raise RuntimeError(f"Elasticsearch item cleanup incomplete: {result}")
        return result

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


def _index_body(
    *,
    text_analyzer: str = "smartcn",
    embedding_dimension: int = 1024,
    embedding_space: EmbeddingSpace | None = None,
) -> dict[str, Any]:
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
    mappings: dict[str, Any] = {"dynamic": "strict", "properties": properties}
    if embedding_space is not None:
        properties[EMBEDDING_SPACE_FIELD] = {"type": "keyword"}
        mappings["_meta"] = {"embedding_space": embedding_space.metadata()}
    return {
        "settings": {
            "number_of_shards": 1,
            "number_of_replicas": 0,
        },
        "mappings": mappings,
    }
