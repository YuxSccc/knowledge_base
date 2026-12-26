from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from test_retrieval import _seed

from personal_kb import query_parser_llm
from personal_kb.app import KnowledgeBaseApp
from personal_kb.query_schema import CanonicalQuery, SortClause, TimeRange
from personal_kb.retrieval.query_builder import time_bounds
from personal_kb.retrieval.ranking import group_by_item
from personal_kb.retrieval.utils import _to_ts

# Monday at 00:01 in Shanghai, still Sunday in UTC.
NOW = datetime(2026, 12, 13, 16, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize(("order", "expected"), [("asc", "item_a"), ("desc", "item_b")])
def test_ask_applies_publication_order_before_limiting_to_one_item(tmp_path, order, expected):
    app = KnowledgeBaseApp(tmp_path)
    try:
        _seed(app.db, app.paths)
        newer = _seed(app.db, app.paths, item_id="item_b")
        app.db.upsert_item({**newer, "source_published_at": "2026-04-03T10:00:00+08:00"})
        vector = [0.1] * app.settings.embedding_dimension
        with patch.object(app.index_service.embedding_client, "embed_texts", return_value=[vector, vector]):
            app.index()

        answer = app.answer_service
        with (
            patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser,
            patch.object(answer.retrieval.embedding_client, "embed_query", return_value=vector),
            patch.object(answer.retrieval.rerank_client, "rerank", side_effect=RuntimeError("offline")),
            patch.object(answer, "_call_llm", return_value={}),
        ):
            parser.return_value.parse.return_value.validated_schema = {
                "mode": "item_summary",
                "primary_topics": ["石油"],
                "sort": [{"field": "published_at", "order": order}],
                "limit_items": 1,
            }
            result = app.ask("石油")
        assert result["retrieval"]["bm25_hits"][0]["item_id"] == expected
        assert [citation["item_id"] for citation in result["citations"]] == [expected, expected]
    finally:
        app.db.close()


@pytest.mark.parametrize(("order", "first"), [("asc", "earlier"), ("desc", "later")])
def test_grouped_publication_sort_places_unknown_dates_last(order, first):
    canonical = CanonicalQuery(mode="item_summary", sort=[SortClause("published_at", order)])
    hits = [
        {"item_id": "unknown", "published_at_ts": 0, "score": 1},
        {"item_id": "later", "published_at_ts": 300, "score": 0.2},
        {"item_id": "earlier", "published_at_ts": -100, "score": 0.1},
    ]
    grouped = group_by_item(hits, canonical=canonical, limit=3)
    assert grouped[0]["item_id"] == first
    assert grouped[-1]["item_id"] == "unknown"


def test_grouped_sort_respects_explicit_field_priority_and_tie_break_direction():
    canonical = CanonicalQuery(
        mode="series_slice_summary", sort=[SortClause("relevance", "desc"), SortClause("published_at", "asc")]
    )
    hits = [
        {"item_id": "later", "published_at_ts": 300, "score": 0.8},
        {"item_id": "earlier", "published_at_ts": 100, "score": 0.8},
        {"item_id": "best", "published_at_ts": 200, "score": 0.9},
    ]
    grouped = group_by_item(hits, canonical=canonical, limit=3)
    assert [group["item_id"] for group in grouped] == ["best", "earlier", "later"]


def test_same_day_range_includes_the_full_shanghai_day() -> None:
    start, end = time_bounds(TimeRange(gte="2026-12-13", lte="2026-12-13"), NOW)
    assert start == int(datetime(2026, 12, 12, 16, tzinfo=timezone.utc).timestamp())
    assert end == int(datetime(2026, 12, 13, 15, 59, 59, tzinfo=timezone.utc).timestamp())

    # Date-only documents already in the index store midnight UTC.
    indexed = _to_ts("2026-12-13")
    assert indexed == int(datetime(2026, 12, 13, tzinfo=timezone.utc).timestamp())
    assert start <= indexed <= end


@pytest.mark.parametrize(
    ("upper_bound", "utc_end"),
    [
        ("2026-12-13T21:30:00+08:00", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
        ("2026-12-13T13:30:00Z", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
        ("2026-12-13T13:30:00", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
        ("2026-12-13 21:30:00+08:00", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
    ],
)
def test_timed_bounds_keep_the_time_and_offset(upper_bound: str, utc_end: datetime) -> None:
    bounds = time_bounds(TimeRange(gte="2026-12-13T09:30:00-04:00", lte=upper_bound), NOW)
    instant = int(utc_end.timestamp())
    assert bounds == (instant, instant)


def test_one_sided_date_end_covers_the_last_local_second_and_overrides_preset() -> None:
    bounds = time_bounds(TimeRange(preset="recent", lte="2026-12-13"), NOW)
    last_local_second = int(datetime(2026, 12, 13, 15, 59, 59, tzinfo=timezone.utc).timestamp())
    assert bounds == (None, last_local_second)


@pytest.mark.parametrize(
    ("preset", "start", "end"),
    [
        ("yesterday", "2026-12-13", "2026-12-13T23:59:59"),
        ("last_week", "2026-12-07", "2026-12-13T23:59:59"),
        ("this_week", "2026-12-14", None),
        ("this_month", "2026-12-01", None),
        ("recent", "2026-10-30", None),
        ("latest", "2026-10-30", None),
    ],
)
def test_relative_presets_round_at_shanghai_calendar_boundaries(preset: str, start: str, end: str | None) -> None:
    lower = datetime.fromisoformat(f"{start}T00:00:00+08:00")
    upper = datetime.fromisoformat(f"{end}+08:00") if end else NOW
    assert time_bounds(TimeRange(preset=preset), NOW) == (int(lower.timestamp()), int(upper.timestamp()))


def test_parser_catalog_uses_shanghai_date_when_host_is_still_on_previous_day(tmp_path: Path) -> None:
    instant = datetime(2026, 12, 13, 16, 1, tzinfo=timezone.utc)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)

    parser = query_parser_llm.RemoteOneShotQuerySchemaParser(root=tmp_path)
    with (
        patch.object(query_parser_llm, "Database"),
        patch.object(query_parser_llm, "build_query_parser_catalog", return_value=(Mock(to_dict=dict), {})),
        patch.object(query_parser_llm, "datetime", FixedDatetime),
    ):
        catalog, _ = parser.export_catalog()

    assert catalog["runtime_context"]["current_date"] == "2026-12-14"
