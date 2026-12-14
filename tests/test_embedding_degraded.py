from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from test_retrieval import _seed, _settings

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.retrieval.indexing import IndexService
from personal_kb.retrieval.search import RetrievalService


@pytest.fixture
def library(tmp_path):
    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        settings = replace(_settings(tmp_path), embedding_dimension=2)
        item = _seed(db, paths)
        index = IndexService(paths=paths, settings=settings, db=db)
        with patch.object(index.embedding_client, "embed_texts", return_value=[[1, 0], [0, 1]]) as embed:
            assert index.index_items([item])[0]["status"] == "indexed"
            assert index.index_items([item])[0]["reason"] == "already_indexed"
            embed.assert_called_once()
        with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser:
            parsed = SimpleNamespace(validated_schema={"mode": "topic_summary"}, catalog={}, to_dict=dict)
            parser.return_value.parse.return_value = parsed
            yield (
                parsed,
                lambda **kw: RetrievalService(
                    root=tmp_path,
                    paths=paths,
                    settings=replace(settings, **kw),
                    db=db,
                ),
            )
    finally:
        db.close()


def test_same_dimension_different_model_preserves_lexical_and_date_only_discovery(library):
    parsed, factory = library
    service = factory(embedding_model="different")
    with (
        patch.object(service.embedding_client, "embed_query") as embed,
        patch.object(service.rerank_client, "rerank", side_effect=RuntimeError("unavailable")),
    ):
        result = service.retrieve("石油")
        assert result["retrieval_plan"]["vector_status"] == "rebuild_required"
        assert result["retrieval_plan"]["engine"] == "sqlite_bm25"
        assert [h["topic"] for h in result["hits"]] == ["石油"]
        parsed.validated_schema = {"mode": "discover_recent", "time_range": {"gte": "2026-04-01", "lte": "2026-04-01"}}
        assert len(service.retrieve("这天发了什么")["hits"]) == 2
        embed.assert_not_called()


def test_hybrid_reranks_only_merged_candidates_and_records_usage_without_vectors(library):
    parsed, factory = library
    parsed.validated_schema.update(creators=["alias"], series=["weekly_wrap"])
    parsed.catalog = {"creators_catalog": [{"display_name": "Ariston", "aliases": ["alias"]}]}
    service = factory(retrieval_rerank_candidates=2)
    service.embedding_client.last_usage = {"total_tokens": 9}
    with (
        patch.object(service.embedding_client, "embed_query", return_value=[0.0, 1.0]),
        patch.object(
            service.rerank_client,
            "rerank",
            return_value={
                "output": {"results": [{"index": 1, "relevance_score": 0.8}, {"index": 0, "relevance_score": 0.6}]}
            },
        ) as rerank,
    ):
        result = service.retrieve("石油")
    docs = rerank.call_args.kwargs["documents"]
    assert len(docs) == 2 and "实际利率下行" not in "".join(docs)
    assert result["vector_hits"][0]["topic"] == "黄金"
    assert result["bm25_hits"][0]["topic"] == "石油"
    assert result["hits"][0]["topic"] == "黄金"
    assert result["retrieval_plan"]["vector_status"] == "succeeded"
    assert result["retrieval_plan"]["embedding_usage"] == {"total_tokens": 9}
    assert len(service.db.list_llm_usage_events(operation="embedding_query")) == 1
    assert "query_vector" not in str(result) and "'embedding':" not in str(result)
    assert result["answerability"]["status"] == "ok"


def test_rerank_failure_falls_back_to_rrf_and_obeys_cutoff(library):
    _, factory = library
    service = factory(retrieval_rerank_candidates=1)
    denied = httpx.Response(403, request=httpx.Request("POST", "https://test.invalid"))
    with (
        patch.object(service.embedding_client, "embed_query", return_value=[1, 0]),
        patch.object(
            service.rerank_client,
            "rerank",
            side_effect=httpx.HTTPStatusError(
                "denied",
                request=denied.request,
                response=denied,
            ),
        ) as rerank,
    ):
        result = service.retrieve("石油")
    assert result["retrieval_plan"]["rerank_status"] == "degraded"
    assert len(rerank.call_args.kwargs["documents"]) == len(result["hits"]) == 1
    assert result["hits"][0]["candidate_sources"] == ["bm25", "vector"]
    assert result["hits"][0]["ranking_source"] == "rrf_fallback"
    assert result["rerank_raw_response"]["status_code"] == 403


def test_rebuilt_space_between_embedding_and_read_discards_stale_vector(library):
    _, factory = library
    service = factory()

    def rebuild(_):
        other = factory(embedding_model="new-model")
        index = IndexService(paths=other.paths, settings=other.settings, db=other.db)
        with patch.object(index.embedding_client, "embed_texts", return_value=[[1, 0], [0, 1]]):
            index.index_items(other.db.list_items(), recreate=True)
        return [0.0, 1.0]

    with (
        patch.object(service.embedding_client, "embed_query", side_effect=rebuild),
        patch.object(service.rerank_client, "rerank", side_effect=RuntimeError("unavailable")),
    ):
        result = service.retrieve("石油")
    assert not result["vector_hits"]
    assert result["retrieval_plan"]["vector_status"] == "rebuild_required"
    assert result["bm25_hits"]


def test_missing_local_index_does_not_trigger_paid_requests(tmp_path):
    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        service = RetrievalService(root=tmp_path, paths=paths, settings=_settings(tmp_path), db=db)
        with patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser:
            with pytest.raises(RuntimeError, match="migrate-search"):
                service.retrieve("黄金")
            parser.assert_not_called()
    finally:
        db.close()
