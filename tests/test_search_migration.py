import json
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest
from test_retrieval import _now, _seed, _settings

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.retrieval.documents import DocumentBuilder
from personal_kb.retrieval.embedding_identity import EmbeddingSpace
from personal_kb.retrieval.local_index import LocalIndex
from personal_kb.retrieval.migrate import migrate_search
from personal_kb.retrieval.utils import index_cleanup_target


@pytest.fixture
def source(tmp_path, monkeypatch):
    settings = replace(_settings(tmp_path), embedding_dimension=2)
    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    item = _seed(db, paths)
    db.upsert_item_index_status(
        {
            "item_id": item["item_id"],
            "backend": "elasticsearch",
            "status": "succeeded",
            "document_count": 2,
            "note_updated_at": _now(),
            "indexed_at": _now(),
            "updated_at": _now(),
        }
    )
    monkeypatch.setenv("KB_ES_INDEX", "fixture")
    space = EmbeddingSpace.from_settings(settings)
    metadata = {"settings": {"index": {"uuid": "v1"}}, "mappings": {"_meta": {"embedding_space": space.metadata()}}}
    rows = [
        {
            "_id": d.id,
            "found": True,
            "_source": {
                **d.payload,
                "embedding_space_id": space.id,
                "embedding": [i + 1.0, 1.0],
            },
        }
        for i, d in enumerate(DocumentBuilder(db=db).build(item))
    ]

    ids = [r["_id"] for r in rows]

    def answer(request):
        path = request.url.path.rstrip("/")
        if path == "/fixture/_mget":
            assert request.method == "POST"
            assert json.loads(request.content)["ids"] == ids
            return httpx.Response(200, json={"docs": rows})
        assert request.method == "GET"
        if path == "/fixture/_count":
            return httpx.Response(200, json={"count": 2})
        assert path == "/fixture"
        return httpx.Response(200, json={"fixture": metadata})

    def run():
        return migrate_search(paths=paths, db=db, settings=settings, transport=httpx.MockTransport(answer))

    try:
        yield db, LocalIndex(paths=paths, settings=settings), rows, metadata, run
    finally:
        db.close()


def test_import_existing_vectors_and_metadata_without_embedding_or_overwrite(source):
    db, store, rows, _, run = source
    with patch("personal_kb.retrieval.clients.DashScopeEmbeddingClient.embed_texts", side_effect=AssertionError):
        result = run()
    assert result["cards"] == 2 and result["items"] == 1
    assert store.get_current_index_uuid()
    assert db.get_item_index_status("item_a")["backend"] == "sqlite"
    assert index_cleanup_target() in db.index_targets_for_item("item_a")
    with store.reader() as conn:
        assert conn.execute("SELECT count(*) FROM card_fts WHERE card_fts MATCH '黄金'").fetchone()[0] == 1
        assert (
            conn.execute("SELECT hex(embedding) FROM vectors ORDER BY card_id").fetchall()[0][0] == "0000803F0000803F"
        )
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with pytest.raises(FileExistsError):
        run()


@pytest.mark.parametrize("problem", ["model", "id", "payload", "vector", "dimension", "missing", "space", "stale"])
def test_invalid_source_leaves_no_published_database_or_updated_status(source, problem):
    db, store, rows, metadata, run = source
    if problem == "model":
        metadata["mappings"]["_meta"]["embedding_space"]["model"] = "other"
    if problem == "id":
        rows[-1]["_id"] = rows[0]["_id"]
    if problem == "payload":
        rows[-1]["_source"]["summary"] = "outdated"
    if problem == "dimension":
        rows[-1]["_source"]["embedding"] = [1]
    if problem == "vector":
        rows[-1]["_source"]["embedding"] = [0, 0]
    if problem == "missing":
        rows[-1]["found"] = False
    if problem == "space":
        rows[0]["_source"]["embedding_space_id"] = "unknown"
    if problem == "stale":
        db.conn.execute("UPDATE item_index_status SET note_updated_at = 'changed'")
        db.conn.commit()
    with pytest.raises((RuntimeError, ValueError)):
        run()
    assert not store.path.exists()
    assert db.get_item_index_status("item_a")["backend"] == "elasticsearch"
    assert index_cleanup_target() not in db.index_targets_for_item("item_a")
