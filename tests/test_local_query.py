from __future__ import annotations

import json
import sqlite3
import struct
from datetime import datetime, timedelta, timezone

import pytest

from personal_kb.query_schema import CanonicalQuery, SortClause, TimeRange
from personal_kb.retrieval.local_index import _SCHEMA
from personal_kb.retrieval.query_builder import search_cards

NOW = datetime(2026, 12, 14, 1, tzinfo=timezone.utc)


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    try:
        yield conn
    finally:
        conn.close()


def add(
    db,
    doc_id,
    head="",
    abstract="",
    extra="",
    *,
    creator="alice",
    organizations=(),
    series=("weekly",),
    source="video",
    published=NOW,
    types=(),
    vector=(1, 0),
):
    card_id = db.execute(
        "INSERT INTO cards VALUES(NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            doc_id,
            f"item-{doc_id}",
            creator,
            json.dumps(organizations),
            json.dumps(series),
            source,
            int(published.timestamp()) if published else 0,
            json.dumps(types),
            json.dumps({"topic": doc_id}),
        ),
    ).lastrowid
    db.execute(
        "INSERT INTO card_fts(rowid, headtext, abstracttext, extra) VALUES(?, ?, ?, ?)",
        (card_id, head, abstract, extra),
    )
    if vector is not None:
        db.execute("INSERT INTO vectors VALUES(?, ?)", (card_id, struct.pack("<2f", *vector)))


def search(db, query="", vector=None, catalog=None, pending=None, limit=30, **kwargs):
    return search_cards(
        db,
        query=query,
        canonical=CanonicalQuery(mode="topic_summary", **kwargs),
        catalog=catalog or {},
        pending=pending or [],
        query_vector=vector,
        bm25_limit=limit,
        vector_limit=limit,
        now=NOW,
    )


def ids(hits):
    return [hit["_id"] for hit in hits]


def test_both_retrievers_apply_identity_union_and_other_filters_before_cutoff(db):
    add(db, "pending", "oil")
    add(db, "wrong-source", "oil", source="audio")
    add(db, "wrong-series", "oil", series=("weekly2",))
    add(db, "wrong-identity", "oil", creator="bob", organizations=("group2",))
    add(db, "creator", "oil", vector=(3, 4))
    add(
        db,
        "org",
        "oil",
        creator="bob",
        organizations=("other", "group"),
        series=("daily", "weekly"),
        vector=(0, 2),
    )
    db.execute("PRAGMA query_only = ON")
    lexical, semantic = search(
        db,
        query="oil",
        vector=[10, 0],
        limit=2,
        pending=["item-pending"],
        creators=["A"],
        organizations=["group"],
        series=["weekly"],
        source_types=["video"],
        catalog={"creators_catalog": [{"display_name": "Alice", "aliases": ["alice", "A"]}]},
    )
    assert ids(lexical) == ids(semantic) == ["creator", "org"]
    assert semantic == [
        {"_id": "creator", "_score": pytest.approx(0.6), "_source": {"topic": "creator"}},
        {"_id": "org", "_score": 0.0, "_source": {"topic": "org"}},
    ]


def test_primary_requires_any_term_and_optional_channels_add_best_column_only(db):
    add(db, "all", "oil price", "oil price", "risk")
    add(db, "head", "oil other", "other other", "other")
    add(db, "abstract", "other other", "oil other", "other")
    add(db, "extra", "other other", "other other", "oil")
    add(db, "optional", "price", "price", "risk")
    lexical, semantic = search(
        db,
        primary_topics=["gold", "oil"],
        secondary_topics=["price"],
        intent_terms=["risk"],
    )
    assert not semantic
    assert ids(lexical) == ["all", "head", "abstract", "extra"]
    # FTS5 computes document frequency within each selected column.
    oil = -db.execute("SELECT bm25(card_fts) FROM card_fts WHERE card_fts MATCH 'headtext:oil'").fetchone()[0]
    extra = -db.execute("SELECT bm25(card_fts) FROM card_fts WHERE card_fts MATCH 'extra:oil'").fetchone()[0]
    price = -db.execute("SELECT bm25(card_fts) FROM card_fts WHERE card_fts MATCH 'headtext:price'").fetchone()[0]
    risk = -db.execute("SELECT bm25(card_fts) FROM card_fts WHERE card_fts MATCH 'extra:risk'").fetchone()[0]
    assert [hit["_score"] for hit in lexical] == pytest.approx(
        [8 * oil + 3 * price + 0.5 * risk, 8 * oil, 5 * oil, 0.8 * extra],
    )


def test_query_fallback_quotes_operators_and_bounds_long_queries(db):
    add(db, "oil", "oil")
    add(db, "other", "other")
    lexical, _ = search(db, query='"oil" OR (* : - ' + " ".join(f"word{i}" for i in range(2000)))
    assert ids(lexical) == ["oil"]


def test_optional_only_ignores_fallback_and_focus_boosts_once(db):
    add(db, "other", "other")
    add(db, "match", "oil")
    add(db, "focused", "other", types=("viewpoint", "risk"))
    lexical, _ = search(db, query="unmatched", intent_terms=["oil"], focus_types=["viewpoint", "risk"])
    assert ids(lexical) == ["focused", "match", "other"]
    assert lexical[0]["_score"] - lexical[-1]["_score"] == pytest.approx(1.5)


def test_semantic_candidates_are_independent_of_terms_age_and_lexical_sort(db):
    add(db, "old", "other", vector=(0.5, 0), published=NOW - timedelta(days=180))
    add(db, "new", "oil", vector=(10, 10))
    add(db, "unembedded", "oil", vector=None)
    add(db, "opposite", "other", vector=(-9, 0))
    lexical, semantic = search(db, query="oil", vector=[2, 0], sort=[SortClause("published_at", "desc")])
    assert ids(lexical) == ["new", "unembedded"]
    assert ids(semantic) == ["old", "new", "opposite"]
    assert [hit["_score"] for hit in semantic] == pytest.approx([1, 0.5**0.5, -1])


@pytest.mark.parametrize(("preset", "days"), [(None, 90), ("recent", 15), ("latest", 15)])
def test_gaussian_decay_and_explicit_sort_with_missing_dates_last(db, preset, days):
    add(db, "old", "oil", published=NOW - timedelta(days=days))
    add(db, "now", "oil")
    add(db, "missing", "oil", published=None)
    lexical, _ = search(db, query="oil", time_range=TimeRange(preset=preset), sort=[SortClause("published_at", "asc")])
    assert ids(lexical) == (["old", "now", "missing"] if preset is None else ["old", "now"])
    assert lexical[0]["_score"] == pytest.approx(0.5 * lexical[1]["_score"])


def test_shanghai_day_bounds_include_both_endpoints_for_both_retrievers(db):
    start = datetime(2026, 12, 12, 16, tzinfo=timezone.utc)
    for doc, offset in [("before", -1), ("start", 0), ("end", 86399), ("after", 86400)]:
        add(db, doc, "oil", published=start + timedelta(seconds=offset))
    lexical, semantic = search(db, query="oil", vector=[1, 0], time_range=TimeRange(gte="2026-12-13", lte="2026-12-13"))
    assert ids(lexical) == ids(semantic) == ["start", "end"]
    assert lexical[0]["_score"] == lexical[1]["_score"]


def test_cosine_ranking_spans_batches_and_only_loads_winning_payloads(db):
    for i in range(1025):
        add(db, str(i), "other", vector=(1, 1))
    db.execute("UPDATE cards SET payload = 'not valid JSON'")
    add(db, "gold", "黄金 期权", vector=(1e30, 0))
    lexical, semantic = search(db, query="黄金期权", vector=[1, 0], limit=1)
    assert ids(lexical) == ids(semantic) == ["gold"]
    assert semantic[0]["_score"] == pytest.approx(1.0)


def test_missing_date_sentinel_is_sorted_last_and_excluded_by_time_filters(db):
    add(db, "missing", "oil", published=datetime.fromtimestamp(0, timezone.utc))
    add(db, "dated", "oil")
    lexical, _ = search(db, query="oil", sort=[SortClause("published_at", "asc")])
    assert ids(lexical) == ["dated", "missing"]
    lexical, semantic = search(db, query="oil", vector=[1, 0], time_range=TimeRange(lte="2026-12-15"))
    assert ids(lexical) == ids(semantic) == ["dated"]
