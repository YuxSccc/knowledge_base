from __future__ import annotations

import logging
from typing import Any

import httpx

from ..config import AppPaths, Settings
from ..db import Database
from ..query_parser_llm import RemoteOneShotQuerySchemaParser
from ..query_schema import CanonicalQuery
from ..storage import stable_id
from ..utils import utc_now_iso
from .clients import DashScopeEmbeddingClient, DashScopeRerankClient, ElasticsearchClient
from .embedding_identity import EmbeddingSpace
from .query_builder import (
    apply_time_decay,
    build_schema_filtered_candidate_request,
    build_search_request,
    build_vector_search_request,
    expand_creator_terms,
    filters,
    multi_match,
    preset_time_filter,
    redact_vector_request,
    time_decay,
)
from .ranking import (
    apply_rerank,
    assess_answerability,
    group_by_item,
    merge_candidates,
    normalize_hits,
    rerank_text,
)

from .utils import index_cleanup_target

logger = logging.getLogger(__name__)


class ElasticsearchRetrievalService:
    def __init__(self, *, root: Any, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.cleanup_target = index_cleanup_target(settings)
        self.embedding_space = EmbeddingSpace.from_settings(settings)
        self.embedding_client = DashScopeEmbeddingClient(settings=settings)
        self.rerank_client = DashScopeRerankClient(settings=settings)

    def retrieve(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        parser = RemoteOneShotQuerySchemaParser(root=self.root, paths=self.paths, settings=self.settings)
        parse_artifact = parser.parse(query)
        canonical = CanonicalQuery.from_dict(parse_artifact.validated_schema)
        catalog = getattr(parse_artifact, "catalog", {})
        client = ElasticsearchClient(settings=self.settings)
        vector_status = "rebuild_required"
        vector_request: dict[str, Any] | None = None
        vector_raw: dict[str, Any] = {}
        embedding_usage: dict[str, Any] = {}
        try:
            use_vectors = client.has_current_embedding_space()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 403:
                raise
            vector_status = "metadata_unavailable"
            use_vectors = False

        lexical_query = query
        if (
            not use_vectors
            and canonical.mode in {"discover_recent", "series_slice_summary"}
            and not canonical.topics
            and any("range" in clause for clause in self._filters(canonical, catalog=catalog))
        ):
            lexical_query = ""
        bm25_request = self._build_search_request(
            query=lexical_query,
            canonical=canonical,
            limit=limit,
            catalog=catalog,
        )
        pending_cleanup = self.db.pending_index_cleanup(self.cleanup_target)
        bm25_request["size"] = self.settings.retrieval_bm25_candidates
        self._exclude_pending_cleanup(bm25_request, pending_cleanup)
        bm25_raw = client.search(bm25_request)

        if use_vectors:
            query_vector = self.embedding_client.embed_query(query)
            embedding_usage = getattr(self.embedding_client, "last_usage", {}) or {}
            if not isinstance(embedding_usage, dict):
                embedding_usage = {}
            embedding_usage_events = getattr(self.embedding_client, "last_usage_events", []) or []
            if not isinstance(embedding_usage_events, list):
                embedding_usage_events = []
            if embedding_usage:
                self._record_embedding_usage(
                    query=query,
                    usage=embedding_usage,
                    metadata={
                        "batches": embedding_usage_events,
                        "embedding_dimension": self.embedding_space.dimension,
                        "embedding_space_id": self.embedding_space.id,
                        "schema": canonical.to_dict(),
                    },
                )
            vector_request = self._build_vector_search_request(
                canonical=canonical,
                catalog=catalog,
                query_vector=query_vector,
                size=self.settings.retrieval_vector_candidates,
            )
            self._exclude_pending_cleanup(vector_request, pending_cleanup)
            vector_raw = client.search(vector_request)
            vector_status = "succeeded"

        bm25_raw, vector_raw = self._filter_live_item_hits(bm25_raw, vector_raw)
        bm25_hits = self._normalize_hits(raw=bm25_raw, canonical=canonical, retrieval_source="bm25")
        vector_hits = self._normalize_hits(raw=vector_raw, canonical=canonical, retrieval_source="vector")

        candidates = self._merge_candidates(bm25_hits, vector_hits, limit=self.settings.retrieval_rerank_candidates)
        rerank_documents = [self._rerank_text(hit) for hit in candidates]
        rerank_status = "succeeded"
        try:
            rerank_raw = self.rerank_client.rerank(query=query, documents=rerank_documents)
            hits = self._apply_rerank(candidates=candidates, rerank_raw=rerank_raw)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            rerank_status = "degraded"
            rerank_raw = self._rerank_failure_artifact(exc)
            hits = self._rrf_fallback_hits(candidates)
            logger.warning(
                "rerank unavailable; using RRF candidate order error_type=%s status_code=%s",
                type(exc).__name__,
                rerank_raw.get("status_code"),
            )
        grouped_card_limit = self._grouped_card_limit(canonical)
        grouped = self._group_by_item(
            hits,
            canonical=canonical,
            limit=int(limit or canonical.limit_items or 10),
            max_cards_per_item=grouped_card_limit,
        )
        answerability = self._assess_answerability(
            raw={"hits": {"total": {"value": max(len(bm25_hits), len(vector_hits))}}},
            hits=hits,
            grouped=grouped,
            canonical=canonical,
        )
        return {
            "query": query,
            "schema": canonical.to_dict(),
            "parser": parse_artifact.to_dict(),
            "retrieval_plan": {
                "engine": "elasticsearch_hybrid" if vector_request is not None else "elasticsearch_bm25",
                "bm25_request": bm25_request,
                "vector_request": self._redact_vector_request(vector_request) if vector_request is not None else None,
                "vector_status": vector_status,
                "rrf_candidates": [
                    {
                        "doc_id": hit.get("doc_id"),
                        "item_id": hit.get("item_id"),
                        "card_index": hit.get("card_index"),
                        "candidate_sources": hit.get("candidate_sources") or [],
                        "rrf_score": hit.get("rrf_score"),
                    }
                    for hit in candidates
                ],
                "rerank_request": {
                    "model": self.settings.rerank_model,
                    "top_n": self.settings.rerank_top_n,
                    "candidate_doc_ids": [hit.get("doc_id") for hit in candidates],
                },
                "rerank_status": rerank_status,
                "grouped_card_limit": grouped_card_limit,
                "embedding_usage": embedding_usage,
                "embedding_model": self.embedding_space.model,
            },
            "es_raw_response": {"bm25": bm25_raw, "vector": vector_raw},
            "rerank_raw_response": rerank_raw,
            "bm25_hits": bm25_hits,
            "vector_hits": vector_hits,
            "hits": hits,
            "grouped_hits": grouped,
            "answerability": answerability,
        }

    def _exclude_pending_cleanup(self, request: dict[str, Any], item_ids: list[str]) -> None:
        if not item_ids:
            return
        query = request["query"]
        query = query.get("script_score") or query.get("function_score") or query
        if "query" in query:
            query = query["query"]
        query["bool"].setdefault("must_not", []).append({"terms": {"item_id": item_ids}})

    def _filter_live_item_hits(
        self, bm25_raw: dict[str, Any], vector_raw: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        def item_id(hit: dict[str, Any]) -> str:
            return str((hit.get("_source") or {}).get("item_id") or "")

        bm25_hits = (bm25_raw.get("hits") or {}).get("hits") or []
        vector_hits = (vector_raw.get("hits") or {}).get("hits") or []
        live_ids = self.db.searchable_item_ids(self.cleanup_target, (item_id(hit) for hit in [*bm25_hits, *vector_hits]))

        def filter_hits(raw: dict[str, Any], hits: list[dict[str, Any]]) -> dict[str, Any]:
            filtered = [hit for hit in hits if item_id(hit) in live_ids]
            return {**raw, "hits": {**(raw.get("hits") or {}), "hits": filtered}}

        return filter_hits(bm25_raw, bm25_hits), filter_hits(vector_raw, vector_hits)

    def _build_search_request(
        self,
        *,
        query: str,
        canonical: CanonicalQuery,
        limit: int | None,
        catalog: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return build_search_request(query=query, canonical=canonical, limit=limit, catalog=catalog)

    def _build_schema_filtered_candidate_request(
        self,
        *,
        canonical: CanonicalQuery,
        catalog: dict[str, Any] | None,
        size: int,
    ) -> dict[str, Any]:
        """Fetch only documents that satisfy parser-derived metadata/time filters.

        Hybrid retrieval must apply this same filter before vector scoring; vector
        candidates should never be selected from the full corpus.
        """
        return build_schema_filtered_candidate_request(canonical=canonical, catalog=catalog, size=size)

    def _build_vector_search_request(
        self,
        *,
        canonical: CanonicalQuery,
        catalog: dict[str, Any] | None,
        query_vector: list[float],
        size: int,
    ) -> dict[str, Any]:
        return build_vector_search_request(
            canonical=canonical,
            catalog=catalog,
            query_vector=query_vector,
            embedding_space_id=self.embedding_space.id,
            size=size,
        )

    def _redact_vector_request(self, request: dict[str, Any]) -> dict[str, Any]:
        return redact_vector_request(request)

    def _multi_match(self, terms: list[str], *, fields: list[str], fallback: list[str] | None = None) -> dict[str, Any] | None:
        return multi_match(terms, fields=fields, fallback=fallback)

    def _time_decay(self, canonical: CanonicalQuery) -> dict[str, Any] | None:
        return time_decay(canonical)

    def _apply_time_decay(self, query: dict[str, Any], *, decay: dict[str, Any] | None) -> dict[str, Any]:
        return apply_time_decay(query, decay=decay)

    def _filters(self, canonical: CanonicalQuery, *, catalog: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return filters(canonical, catalog=catalog)

    def _preset_time_filter(self, canonical: CanonicalQuery) -> dict[str, Any] | None:
        return preset_time_filter(canonical)

    def _expand_creator_terms(self, creators: list[str], *, catalog: dict[str, Any] | None = None) -> list[str]:
        return expand_creator_terms(creators, catalog=catalog)

    def _normalize_hits(self, *, raw: dict[str, Any], canonical: CanonicalQuery, retrieval_source: str) -> list[dict[str, Any]]:
        return normalize_hits(raw=raw, canonical=canonical, retrieval_source=retrieval_source)

    def _merge_candidates(self, bm25_hits: list[dict[str, Any]], vector_hits: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
        return merge_candidates(bm25_hits, vector_hits, limit=limit)

    def _apply_rerank(self, *, candidates: list[dict[str, Any]], rerank_raw: dict[str, Any]) -> list[dict[str, Any]]:
        return apply_rerank(candidates=candidates, rerank_raw=rerank_raw)

    def _rrf_fallback_hits(self, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        for candidate in candidates:
            hit = dict(candidate)
            hit["score"] = float(hit.get("rrf_score") or 0.0)
            hit["ranking_source"] = "rrf_fallback"
            hits.append(hit)
        return hits

    def _rerank_failure_artifact(self, exc: Exception) -> dict[str, Any]:
        status_code = None
        if isinstance(exc, httpx.HTTPStatusError):
            status_code = exc.response.status_code
        return {
            "status": "unavailable",
            "error_type": type(exc).__name__,
            "status_code": status_code,
        }

    def _rerank_text(self, hit: dict[str, Any]) -> str:
        return rerank_text(hit)

    def _group_by_item(
        self,
        hits: list[dict[str, Any]],
        *,
        canonical: CanonicalQuery,
        limit: int,
        max_cards_per_item: int,
    ) -> list[dict[str, Any]]:
        return group_by_item(hits, canonical=canonical, limit=limit, max_cards_per_item=max_cards_per_item)

    def _grouped_card_limit(self, canonical: CanonicalQuery) -> int:
        if canonical.mode in {"item_summary", "series_slice_summary"}:
            return 12
        if canonical.limit_items == 1:
            return 12
        return 3

    def _assess_answerability(
        self,
        *,
        raw: dict[str, Any],
        hits: list[dict[str, Any]],
        grouped: list[dict[str, Any]],
        canonical: CanonicalQuery,
    ) -> dict[str, Any]:
        return assess_answerability(raw=raw, hits=hits, grouped=grouped, canonical=canonical)

    def _record_embedding_usage(self, *, query: str, usage: dict[str, Any], metadata: dict[str, Any]) -> None:
        created_at = utc_now_iso()
        self.db.insert_llm_usage_event(
            {
                "event_id": stable_id("usage", f"embedding_query:{query}:{created_at}", length=32),
                "scope_type": "query",
                "scope_id": stable_id("query", query, length=24),
                "operation": "embedding_query",
                "provider": self.embedding_space.provider,
                "model": self.embedding_space.model,
                "usage_json": usage,
                "metadata_json": metadata,
                "created_at": created_at,
            }
        )
