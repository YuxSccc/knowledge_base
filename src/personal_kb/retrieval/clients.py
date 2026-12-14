from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from .embedding_identity import EmbeddingSpace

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
