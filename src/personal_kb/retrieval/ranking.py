from __future__ import annotations

import json
from typing import Any

from ..query_schema import CanonicalQuery
from .utils import GENERIC_QUERY_TOPICS, _join_search_text, _string_list


def normalize_hits(*, raw: dict[str, Any], canonical: CanonicalQuery, retrieval_source: str) -> list[dict[str, Any]]:
    rows = ((raw.get("hits") or {}).get("hits") or []) if isinstance(raw, dict) else []
    hits: list[dict[str, Any]] = []
    for row in rows:
        source = row.get("_source") or {}
        text_blob = json.dumps(source, ensure_ascii=False)
        matched_terms = [term for term in canonical.topics if term and term in text_blob]
        score = float(row.get("_score") or 0)
        hits.append(
            {
                "doc_id": row.get("_id") or f"{source.get('item_id')}::card::{source.get('card_index')}",
                "item_id": source.get("item_id") or "",
                "card_index": source.get("card_index"),
                "topic": source.get("topic") or "",
                "score": score,
                "raw_score": score,
                "candidate_sources": [retrieval_source],
                "title": source.get("canonical_title") or source.get("title") or "",
                "creator": source.get("creator") or "",
                "published_at": source.get("published_at") or "",
                "published_at_ts": source.get("published_at_ts") or 0,
                "series": source.get("series_names") or [],
                "source_url": source.get("source_url") or "",
                "summary": source.get("summary") or "",
                "details": source.get("details") or [],
                "tables": source.get("tables") or [],
                "tables_text": source.get("tables_text") or "",
                "matched_terms": matched_terms,
                "highlight": row.get("highlight") or {},
                "metadata": {
                    "organizations": source.get("organizations") or [],
                    "source_type": source.get("source_type") or "",
                    "types": source.get("types") or [],
                    "canonical_terms": source.get("canonical_terms") or [],
                    "surface_terms": source.get("surface_terms") or [],
                },
            }
        )
    return hits


def merge_candidates(bm25_hits: list[dict[str, Any]], vector_hits: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    by_doc_id: dict[str, dict[str, Any]] = {}
    for source_name, hits in [("bm25", bm25_hits), ("vector", vector_hits)]:
        for rank, hit in enumerate(hits, start=1):
            doc_id = str(hit.get("doc_id") or "")
            if not doc_id:
                continue
            row = by_doc_id.setdefault(
                doc_id,
                {
                    **hit,
                    "candidate_sources": [],
                    "rrf_score": 0.0,
                    "bm25_rank": None,
                    "vector_rank": None,
                    "bm25_score": None,
                    "vector_score": None,
                },
            )
            row["rrf_score"] = float(row.get("rrf_score") or 0.0) + 1.0 / (60 + rank)
            if source_name not in row["candidate_sources"]:
                row["candidate_sources"].append(source_name)
            row[f"{source_name}_rank"] = rank
            row[f"{source_name}_score"] = hit.get("raw_score")
            if source_name == "bm25":
                row.update({key: value for key, value in hit.items() if key not in {"candidate_sources"}})
    return sorted(by_doc_id.values(), key=lambda row: float(row.get("rrf_score") or 0.0), reverse=True)[:limit]


def apply_rerank(*, candidates: list[dict[str, Any]], rerank_raw: dict[str, Any]) -> list[dict[str, Any]]:
    results = ((rerank_raw.get("output") or {}).get("results") or []) if isinstance(rerank_raw, dict) else []
    hits: list[dict[str, Any]] = []
    for result in results:
        index = int(result.get("index"))
        if index < 0 or index >= len(candidates):
            continue
        hit = dict(candidates[index])
        score = float(result.get("relevance_score") or 0.0)
        hit["score"] = score
        hit["rerank_score"] = score
        hits.append(hit)
    return hits


def rerank_text(hit: dict[str, Any]) -> str:
    return _join_search_text(
        [
            f"标题: {hit.get('title') or ''}",
            f"作者: {hit.get('creator') or ''}",
            f"发布时间: {hit.get('published_at') or ''}",
            f"系列: {'；'.join(_string_list(hit.get('series')))}",
            f"主题: {hit.get('topic') or ''}",
            f"摘要: {hit.get('summary') or ''}",
            ["标准词: " + item for item in _string_list((hit.get("metadata") or {}).get("canonical_terms"))],
            ["表层词: " + item for item in _string_list((hit.get("metadata") or {}).get("surface_terms"))],
        ]
    )


def group_by_item(hits: list[dict[str, Any]], *, canonical: CanonicalQuery, limit: int) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for hit in hits:
        item_id = str(hit.get("item_id") or "")
        if not item_id:
            continue
        group = grouped.setdefault(
            item_id,
            {
                "item_id": item_id,
                "title": hit.get("title") or "",
                "creator": hit.get("creator") or "",
                "published_at": hit.get("published_at") or "",
                "published_at_ts": hit.get("published_at_ts") or 0,
                "series": hit.get("series") or [],
                "organizations": (hit.get("metadata") or {}).get("organizations") or [],
                "source_url": hit.get("source_url") or "",
                "score": 0.0,
                "cards": [],
            },
        )
        group["score"] = max(float(group["score"]), float(hit.get("score") or 0))
        if len(group["cards"]) < 3:
            group["cards"].append(hit)
    ordered = list(grouped.values())
    specific = specific_topics(canonical.primary_topics or canonical.topics)
    chronological_mode = _prefers_chronological_item_order(canonical=canonical, specific_topics=specific)
    if chronological_mode:
        ordered.sort(
            key=lambda row: (int(row.get("published_at_ts") or 0), float(row.get("score") or 0)),
            reverse=True,
        )
    else:
        ordered.sort(
            key=lambda row: (float(row.get("score") or 0), int(row.get("published_at_ts") or 0)),
            reverse=True,
        )
    return ordered[:limit]


def _prefers_chronological_item_order(*, canonical: CanonicalQuery, specific_topics: list[str]) -> bool:
    if specific_topics:
        return False
    if canonical.sort and canonical.sort[0].field == "published_at":
        return True
    return canonical.mode in {"discover_recent", "series_slice_summary"}


def assess_answerability(
    *,
    raw: dict[str, Any],
    hits: list[dict[str, Any]],
    grouped: list[dict[str, Any]],
    canonical: CanonicalQuery,
) -> dict[str, Any]:
    total = ((raw.get("hits") or {}).get("total") or {}) if isinstance(raw, dict) else {}
    total_hits = total.get("value", 0) if isinstance(total, dict) else 0
    matched_topic_hits = sum(1 for hit in hits[:10] if hit.get("matched_terms"))
    specific = specific_topics(canonical.primary_topics or canonical.topics)
    primary_specific_topic = specific[0] if specific else None
    matched_specific_topic_hits = sum(
        1 for hit in hits[:10] if any(term in (hit.get("matched_terms") or []) for term in specific)
    )
    matched_primary_specific_topic_hits = sum(
        1 for hit in hits[:10] if primary_specific_topic and primary_specific_topic in (hit.get("matched_terms") or [])
    )
    reasons: list[str] = []
    status = "ok"
    if not hits or not grouped:
        status = "no_results"
        reasons.append("elasticsearch_returned_no_hits")
    elif primary_specific_topic and matched_primary_specific_topic_hits == 0:
        status = "low_confidence"
        reasons.append("top_hits_do_not_contain_primary_specific_topic")
    elif specific and matched_specific_topic_hits == 0:
        status = "low_confidence"
        reasons.append("top_hits_do_not_contain_specific_parser_topics")
    return {
        "status": status,
        "reasons": reasons,
        "total_hits": total_hits,
        "returned_hits": len(hits),
        "grouped_items": len(grouped),
        "matched_topic_hits_in_top10": matched_topic_hits,
        "specific_topics": specific,
        "matched_specific_topic_hits_in_top10": matched_specific_topic_hits,
        "primary_specific_topic": primary_specific_topic,
        "matched_primary_specific_topic_hits_in_top10": matched_primary_specific_topic_hits,
    }


def specific_topics(topics: list[str]) -> list[str]:
    result: list[str] = []
    for topic in topics:
        text = str(topic or "").strip()
        if not text or text in GENERIC_QUERY_TOPICS:
            continue
        if text not in result:
            result.append(text)
    return result
