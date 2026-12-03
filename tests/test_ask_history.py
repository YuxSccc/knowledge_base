from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from personal_kb.app import KnowledgeBaseApp
from personal_kb.db import Database
from personal_kb.server import create_app


def full_result() -> dict:
    hit = {"title": "资料名", "topic": "卡片主题", "score": 0, "summary": "候选摘要", "details": ["原文"]}
    citation = {
        "id": "E1", "item_id": "item_a", "card_index": 3, "title": "资料名", "topic": "卡片主题",
        "summary": "当时显示的引用摘要", "score": 0, "creator": "作者", "published_at": "2026-05-01",
        "source_url": "https://example.org/a", "candidate_sources": ["bm25", "vector"],
    }
    return {
        "query": "问题", "answer_markdown": "历史答案 [E1]", "citations": [citation],
        "schema": {"topics": ["术语"]}, "answerability": {"status": "ok", "reasons": []},
        "retrieval": {
            "grouped_hits": [{"title": "资料名", "score": 0.75, "cards": [hit]}],
            "bm25_hits": [hit, {"item_id": "旧资料", "score": 0.1}], "hits": [hit], "vector_hits": [],
            "es_raw_response": {"_source": {"embedding": [0.25], "text": "原文"}},
            "retrieval_plan": {
                "embedding_model": "embed", "embedding_usage": {"prompt_tokens": 6},
                "rerank_request": {"model": "rank", "candidate_doc_ids": ["debug-id"]},
            },
            "rerank_raw_response": {"usage": {"total_tokens": 13}, "output": {"documents": ["原文"]}},
        },
        "answer_request": {"messages": ["原文"]}, "answer_raw_response": {"debug": "原文"},
    }


def test_web_ask_persists_the_displayed_answer_and_only_titles_and_scores_for_candidates(tmp_path: Path) -> None:
    result = full_result()
    visible_citation = dict(result["citations"][0])
    result["citations"][0]["details"] = ["额外原文"]
    with patch.object(KnowledgeBaseApp, "ask", return_value=result):
        client = TestClient(create_app(tmp_path))
        fresh = client.post("/api/ask", json={"query": "问题", "limit": 5})
    fresh.raise_for_status()
    entry, = client.get("/api/ask-history").json()["history"]
    with closing(sqlite3.connect(tmp_path / "data/meta.sqlite")) as conn:
        stored = json.loads(conn.execute("SELECT result_json FROM ask_history").fetchone()[0])

    assert stored == fresh.json() == entry["result"]
    for field in ("query", "answer_markdown", "schema", "answerability"):
        assert stored[field] == result[field]
    assert stored["citations"] == [visible_citation]
    stages = stored["retrieval"]
    assert stages["bm25_hits"] == [{"title": "卡片主题", "score": 0}, {"title": "旧资料", "score": 0.1}]
    assert stages["hits"] == [{"title": "卡片主题", "score": 0}]
    assert stages["grouped_hits"] == [{"title": "资料名", "score": 0.75}]
    assert stages["vector_hits"] == []
    assert stages["retrieval_plan"] == {
        "embedding_model": "embed", "embedding_usage": {"prompt_tokens": 6}, "rerank_request": {"model": "rank"},
    }
    assert stages["rerank_raw_response"] == {"usage": {"total_tokens": 13}}
    encoded = json.dumps(stored, ensure_ascii=False)
    for removed in ("es_raw_response", "embedding\"", "answer_request", "answer_raw_response", "候选摘要", "原文"):
        assert removed not in encoded


def legacy_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE ask_history (history_id TEXT PRIMARY KEY, query TEXT NOT NULL, "
            "limit_items INTEGER, result_json TEXT NOT NULL, answer_markdown TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        conn.executemany("INSERT INTO ask_history VALUES (?, ?, ?, ?, ?, ?)", [
            ("a", "问题", 5, json.dumps(full_result()), "历史答案 [E1]", "2026-05-01"),
            ("b", "早期问题", None, "{}", "单独保存的答案", "2026-05-02"),
        ])


def test_existing_history_is_compacted_once_and_keeps_answers_from_legacy_columns(tmp_path: Path) -> None:
    path = tmp_path / "meta.sqlite"
    legacy_database(path)
    with closing(Database(path)) as db:
        early, entry = db.list_ask_history()
        assert (early["result_json"]["query"], early["result_json"]["answer_markdown"]) == ("早期问题", "单独保存的答案")
        assert early["result_json"]["citations"] == []
        assert early["result_json"]["retrieval"]["grouped_hits"] == []
        assert (entry["history_id"], entry["created_at"], entry["limit_items"]) == ("a", "2026-05-01", 5)
        assert entry["result_json"]["citations"] == full_result()["citations"]
        assert "es_raw_response" not in entry["result_json"]["retrieval"]
    with closing(Database(path)) as db:
        assert db.conn.total_changes == 0
        assert db.list_ask_history() == [early, entry]


def test_failed_history_migration_rolls_back_and_retries(tmp_path: Path) -> None:
    path = tmp_path / "meta.sqlite"
    legacy_database(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        before = conn.execute("SELECT * FROM ask_history ORDER BY history_id").fetchall()
        conn.execute(
            "CREATE TRIGGER reject_cleanup BEFORE UPDATE ON ask_history WHEN OLD.history_id = 'b' "
            "BEGIN SELECT RAISE(ABORT, 'test interruption'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="test interruption"):
        Database(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("SELECT * FROM ask_history ORDER BY history_id").fetchall() == before
        conn.execute("DROP TRIGGER reject_cleanup")
    with closing(Database(path)) as db:
        assert "es_raw_response" not in db.list_ask_history()[1]["result_json"]["retrieval"]
