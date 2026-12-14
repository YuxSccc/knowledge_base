from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from personal_kb import query_parser_llm
from personal_kb.query_schema import CanonicalQuery, TimeRange
from personal_kb.retrieval.query_builder import (
    build_schema_filtered_candidate_request,
    build_search_request,
    build_vector_search_request,
    filters,
)
from personal_kb.retrieval.utils import _to_ts


def test_same_day_range_includes_the_full_shanghai_day_in_every_search() -> None:
    canonical = CanonicalQuery(
        mode="discover_recent",
        time_range=TimeRange(gte="2026-12-13", lte="2026-12-13"),
    )
    bm25 = build_search_request(query="", canonical=canonical, limit=5)
    candidates = build_schema_filtered_candidate_request(canonical=canonical, catalog={}, size=5)
    vector = build_vector_search_request(
        canonical=canonical,
        catalog={},
        query_vector=[0.1],
        embedding_space_id="test",
        size=5,
    )
    bounds = {
        "gte": int(datetime(2026, 12, 12, 16, tzinfo=timezone.utc).timestamp()),
        "lte": int(datetime(2026, 12, 13, 15, 59, 59, tzinfo=timezone.utc).timestamp()),
    }
    expected = {"range": {"published_at_ts": bounds}}
    assert expected in bm25["query"]["bool"]["filter"]
    assert expected in candidates["query"]["bool"]["filter"]
    assert expected in vector["query"]["script_score"]["query"]["bool"]["filter"]

    # Date-only documents already in the index store midnight UTC.
    indexed = _to_ts("2026-12-13")
    assert indexed == int(datetime(2026, 12, 13, tzinfo=timezone.utc).timestamp())
    assert bounds["gte"] <= indexed <= bounds["lte"]


@pytest.mark.parametrize(("upper_bound", "utc_end"), [
    ("2026-12-13T21:30:00+08:00", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
    ("2026-12-13T13:30:00Z", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
    ("2026-12-13T13:30:00", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
    ("2026-12-13 21:30:00+08:00", datetime(2026, 12, 13, 13, 30, tzinfo=timezone.utc)),
])
def test_timed_bounds_keep_the_time_and_offset(upper_bound: str, utc_end: datetime) -> None:
    canonical = CanonicalQuery(
        mode="discover_recent",
        time_range=TimeRange(gte="2026-12-13T09:30:00-04:00", lte=upper_bound),
    )
    instant = int(utc_end.timestamp())
    assert filters(canonical) == [{"range": {"published_at_ts": {"gte": instant, "lte": instant}}}]


def test_one_sided_date_end_covers_the_last_local_second_and_overrides_preset() -> None:
    canonical = CanonicalQuery(
        mode="discover_recent", time_range=TimeRange(preset="recent", lte="2026-12-13"),
    )
    last_local_second = int(datetime(2026, 12, 13, 15, 59, 59, tzinfo=timezone.utc).timestamp())
    assert filters(canonical) == [{"range": {"published_at_ts": {"lte": last_local_second}}}]


@pytest.mark.parametrize(("preset", "range_bounds"), [
    ("yesterday", {"gte": "now-1d/d", "lt": "now/d"}),
    ("last_week", {"gte": "now-1w/w", "lt": "now/w"}),
    ("this_week", {"gte": "now/w", "lte": "now"}),
    ("this_month", {"gte": "now/M", "lte": "now"}),
    ("recent", {"gte": "now-45d/d", "lte": "now"}),
    ("latest", {"gte": "now-45d/d", "lte": "now"}),
])
def test_relative_presets_round_at_shanghai_calendar_boundaries(preset: str, range_bounds: dict[str, str]) -> None:
    canonical = CanonicalQuery(mode="discover_recent", time_range=TimeRange(preset=preset))
    assert filters(canonical) == [{"range": {"published_at": {**range_bounds, "time_zone": "Asia/Shanghai"}}}]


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
