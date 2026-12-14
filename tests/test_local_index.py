import json
import sqlite3
from dataclasses import replace

import pytest

from personal_kb.config import AppPaths, Settings
from personal_kb.retrieval.documents import TopicCardDocument
from personal_kb.retrieval.embedding_identity import EmbeddingSpace
from personal_kb.retrieval.local_index import LocalIndex
from personal_kb.retrieval.tokenizer import tokenize


@pytest.fixture
def index(tmp_path):
    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    settings = replace(Settings.from_env(tmp_path), embedding_dimension=2, embedding_model="local-test")
    return LocalIndex(paths=paths, settings=settings)


def card(index, number=1, topic="黄金期权", vector=None, item_id="a"):
    payload = {
        "item_id": item_id,
        "topic": topic,
        "card_index": number,
        "summary": "市场和流动性",
        "embedding": [1.0, -0.5] if vector is None else vector,
        "embedding_space_id": index.embedding_space.id,
    }
    return TopicCardDocument(id=f"{item_id}::card::{number}", item_id=item_id, payload=payload, embedding_text=topic)


def test_search_terms_are_chinese_and_quote_safe():
    tokens = tokenize('黄金 AND "期权" (IV) - 看涨 *').split()
    assert {"黄金", "期权", "iv", "看涨"}.issubset(tokens)
    assert all(t.replace("_", "").isalnum() for t in tokens)


def test_index_is_independent_atomic_and_keeps_vectors_out_of_payload(index):
    assert index.get_current_index_uuid() is None
    assert not index.path.exists()
    index.ensure_index()
    original = [card(index), card(index, 2, "黄金"), card(index, 3, "铜")]
    assert index.replace_item(original) == 0
    bare = [replace(d, payload={k: v for k, v in d.payload.items() if not k.startswith("embedding")}) for d in original]
    assert index.item_is_current(bare)
    assert not index.item_is_current(bare[1:])
    assert not index.item_is_current([replace(bare[0], payload={**bare[0].payload, "topic": "变化"}), *bare[1:]])
    with index.reader() as conn:
        assert conn.execute("SELECT count(*) FROM card_fts WHERE card_fts MATCH '黄金'").fetchone()[0] == 2
        source = json.loads(conn.execute("SELECT payload FROM cards LIMIT 1").fetchone()[0])
        assert "embedding" not in source
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM cards")
        # A reader retains a consistent snapshot while another connection replaces an item.
        assert index.replace_item([card(index, topic="期货")]) == 2
        assert conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == 3
    with index.reader() as conn:
        assert conn.execute("SELECT count(*) FROM card_fts WHERE card_fts MATCH '黄金'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == 1
        assert conn.execute("SELECT length(embedding) FROM vectors").fetchone()[0] == 8
    assert index.delete_items(["a"])["deleted"] == 1
    with index.reader() as conn:
        for table in ("cards", "vectors", "card_fts"):
            assert not conn.execute(f"SELECT * FROM {table}").fetchone()


def test_incomplete_or_foreign_replacement_preserves_previous_cards(index):
    index.ensure_index()
    index.replace_item([card(index)])
    for vector in ([1.0], [0.0, 0.0], [0.0, float("nan")], [float("inf"), 1], [[2], [1]]):
        with pytest.raises(ValueError):
            index.replace_item([card(index, topic="新卡"), card(index, 2, vector=vector)])
    wrong = card(index)
    wrong.payload["embedding_space_id"] = "foreign"
    with pytest.raises(ValueError):
        index.replace_item([wrong])
    with pytest.raises(ValueError):
        index.replace_item([card(index), card(index, item_id="b")])
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        index.replace_item([card(index, topic="新卡"), card(index, topic="重复 ID")])
    with index.reader() as conn:
        assert conn.execute("SELECT count(*) FROM card_fts WHERE card_fts MATCH '黄金'").fetchone()[0] == 1


def test_rebuild_and_delete_invalidate_batch_identity(index, tmp_path):
    index.ensure_index()
    old_id = index.get_current_index_uuid()
    assert old_id
    index.replace_item([card(index)])
    for key in ("embedding_model", "embedding_base_url", "embedding_dimension"):
        settings = replace(index.settings, **{key: 3 if key == "embedding_dimension" else "different"})
        other = LocalIndex(paths=AppPaths.from_root(tmp_path), settings=settings)
        assert other.get_current_index_uuid() is None
        with pytest.raises(RuntimeError, match="index --recreate"):
            other.ensure_index()
    assert index.get_current_index_uuid() == old_id
    index.recreate_index()
    new_id = index.get_current_index_uuid()
    assert new_id and old_id != new_id
    with index.reader() as conn:
        assert not conn.execute("SELECT * FROM cards").fetchone()
    index.delete_index(ignore_missing=True)
    assert index.get_current_index_uuid() is None
    index.ensure_index()
    assert index.get_current_index_uuid() not in (None, new_id, old_id)


def test_index_identity_does_not_persist_credentials(index, tmp_path):
    settings = replace(
        index.settings,
        embedding_base_url="https://user:veryprivate@host/v1?token=veryprivate",
        embedding_api_key="veryprivate",
    )
    store = LocalIndex(paths=AppPaths.from_root(tmp_path), settings=settings)
    store.ensure_index()
    rotated = LocalIndex(paths=AppPaths.from_root(tmp_path), settings=replace(settings, embedding_api_key="rotated"))
    assert rotated.get_current_index_uuid() == store.get_current_index_uuid()
    with store.reader() as conn:
        text = " ".join(conn.iterdump())
    assert "veryprivate" not in text
    assert EmbeddingSpace.from_settings(settings).id in text
