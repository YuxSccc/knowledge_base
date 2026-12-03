from __future__ import annotations

from typing import Any


_CITATION_FIELDS = (
    "id", "item_id", "card_index", "title", "topic", "summary", "score",
    "creator", "organizations", "published_at", "source_url", "candidate_sources",
)


def ask_history_result(result: dict[str, Any], *, query: str, answer_markdown: str) -> dict[str, Any]:
    """Keep what the web console displays, including citations as they appeared at answer time."""
    retrieval = result.get("retrieval") or {}
    stages = {}
    for stage in ("grouped_hits", "hits", "bm25_hits", "vector_hits"):
        stages[stage] = [
            {"title": hit.get("topic") or hit.get("title") or hit.get("item_id") or "", "score": hit.get("score")}
            for hit in retrieval.get(stage) or []
        ]

    plan = retrieval.get("retrieval_plan") or {}
    usage_plan = {key: plan[key] for key in ("embedding_model", "embedding_usage") if key in plan}
    rerank_model = (plan.get("rerank_request") or {}).get("model")
    if rerank_model is not None:
        usage_plan["rerank_request"] = {"model": rerank_model}
    rerank_usage = (result.get("rerank_raw_response") or {}).get("usage")
    if rerank_usage is None:
        rerank_usage = (retrieval.get("rerank_raw_response") or {}).get("usage")

    return {
        "query": result.get("query") or query,
        "answer_markdown": result.get("answer_markdown") or answer_markdown,
        "schema": result.get("schema") or {},
        "answerability": result.get("answerability") or {},
        "citations": [
            {key: citation[key] for key in _CITATION_FIELDS if key in citation}
            for citation in result.get("citations") or []
        ],
        "retrieval": {
            **stages,
            "retrieval_plan": usage_plan,
            "rerank_raw_response": {"usage": rerank_usage} if rerank_usage is not None else {},
        },
    }
