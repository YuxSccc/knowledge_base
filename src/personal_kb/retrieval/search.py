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
from .clients import DashScopeEmbeddingClient, DashScopeRerankClient
from .embedding_identity import EmbeddingSpace
from .local_index import LocalIndex
from .query_builder import search_cards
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


class RetrievalService:
    def __init__(self, *, root: Any, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.cleanup_target = index_cleanup_target()
        self.embedding_space = EmbeddingSpace.from_settings(settings)
        self.embedding_client = DashScopeEmbeddingClient(settings=settings)
        self.rerank_client = DashScopeRerankClient(settings=settings)

    def retrieve(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        index = LocalIndex(paths=self.paths, settings=self.settings)
        if not index.path.is_file():
            raise RuntimeError(
                "Missing search.sqlite. Import the old index with ./kb migrate-search or run ./kb index."
            )
        parser = RemoteOneShotQuerySchemaParser(root=self.root, paths=self.paths, settings=self.settings)
        parse_artifact = parser.parse(query)
        canonical = CanonicalQuery.from_dict(parse_artifact.validated_schema)
        catalog = getattr(parse_artifact, "catalog", {})
        query_vector = None
        embedding_usage: dict[str, Any] = {}
        if index.get_current_index_uuid():
            query_vector = self.embedding_client.embed_query(query)
            embedding_usage = self.embedding_client.last_usage
            if embedding_usage:
                self._record_embedding_usage(
                    query=query,
                    usage=embedding_usage,
                    metadata={
                        "batches": self.embedding_client.last_usage_events,
                        "embedding_dimension": self.embedding_space.dimension,
                        "embedding_space_id": self.embedding_space.id,
                        "schema": canonical.to_dict(),
                    },
                )

        # Embedding runs outside the read transaction. Recheck the space in the
        # same snapshot as both searches in case a CLI rebuild ran meanwhile.
        with index.reader() as conn:
            if not index.current_generation(conn):
                query_vector = None
            lexical_query = query
            dates = canonical.time_range
            if (
                query_vector is None
                and canonical.mode in {"discover_recent", "series_slice_summary"}
                and not canonical.topics
                and (dates.preset or dates.gte or dates.lte)
            ):
                lexical_query = ""
            lexical, semantic = search_cards(
                conn,
                query=lexical_query,
                canonical=canonical,
                catalog=catalog,
                pending=self.db.pending_index_cleanup(self.cleanup_target),
                query_vector=query_vector,
                bm25_limit=self.settings.retrieval_bm25_candidates,
                vector_limit=self.settings.retrieval_vector_candidates,
            )

        # A failed or in-flight deletion may have left stale cards in the index.
        live = self.db.searchable_item_ids(
            self.cleanup_target, (row["_source"]["item_id"] for row in lexical + semantic)
        )

        def live_hits(rows: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
            return normalize_hits(
                rows=[r for r in rows if r["_source"]["item_id"] in live],
                canonical=canonical,
                retrieval_source=source,
            )

        bm25_hits = live_hits(lexical, "bm25")
        vector_hits = live_hits(semantic, "vector")
        candidates = merge_candidates(bm25_hits, vector_hits, limit=self.settings.retrieval_rerank_candidates)
        rerank_documents = [rerank_text(hit) for hit in candidates]
        rerank_status = "succeeded"
        try:
            rerank_raw = self.rerank_client.rerank(query=query, documents=rerank_documents)
            hits = apply_rerank(candidates=candidates, rerank_raw=rerank_raw)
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
        grouped = group_by_item(
            hits,
            canonical=canonical,
            limit=int(limit or canonical.limit_items or 10),
            max_cards_per_item=grouped_card_limit,
        )
        answerability = assess_answerability(
            total_hits=max(len(bm25_hits), len(vector_hits)),
            hits=hits,
            grouped=grouped,
            canonical=canonical,
        )
        return {
            "query": query,
            "schema": canonical.to_dict(),
            "parser": parse_artifact.to_dict(),
            "retrieval_plan": {
                "engine": "sqlite_hybrid" if query_vector is not None else "sqlite_bm25",
                "vector_status": "succeeded" if query_vector is not None else "rebuild_required",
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
            "rerank_raw_response": rerank_raw,
            "bm25_hits": bm25_hits,
            "vector_hits": vector_hits,
            "hits": hits,
            "grouped_hits": grouped,
            "answerability": answerability,
        }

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

    def _grouped_card_limit(self, canonical: CanonicalQuery) -> int:
        if canonical.mode in {"item_summary", "series_slice_summary"}:
            return 12
        if canonical.limit_items == 1:
            return 12
        return 3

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
