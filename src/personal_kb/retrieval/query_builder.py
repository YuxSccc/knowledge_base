from __future__ import annotations

import heapq
import json
import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
from operator import itemgetter
from typing import Any

import numpy as np

from ..query_schema import QUERY_TIME_ZONE, CanonicalQuery, SortClause, TimeRange
from .tokenizer import tokenize
from .utils import DEFAULT_DECAY_SCALE, RECENT_DECAY_SCALE, RECENT_HARD_FILTER_DAYS, _string_list


def search_cards(
    conn: sqlite3.Connection,
    *,
    query: str,
    canonical: CanonicalQuery,
    catalog: dict[str, Any],
    pending: list[str],
    query_vector: list[float] | None,
    bm25_limit: int,
    vector_limit: int,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rank both channels in the caller's read transaction and fetch only winning payloads."""
    now = now or datetime.now(QUERY_TIME_ZONE)
    where, params = _filters(canonical, catalog, pending, now)
    lexical = _lexical_hits(conn, canonical, query, where, params, now, bm25_limit)
    semantic = []
    if query_vector is not None and vector_limit > 0:
        semantic = _vector_hits(conn, query_vector, where, params, vector_limit)

    ids = sorted({card_id for card_id, _ in lexical + semantic})
    sources = {
        card_id: (doc_id, json.loads(payload))
        for card_id, doc_id, payload in conn.execute(
            "SELECT id, doc_id, payload FROM cards WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        )
    }

    def hits(ranked: list[tuple[int, float]]) -> list[dict[str, Any]]:
        return [
            {"_id": sources[card_id][0], "_source": sources[card_id][1], "_score": score} for card_id, score in ranked
        ]

    return hits(lexical), hits(semantic)


def _filters(
    canonical: CanonicalQuery,
    catalog: dict[str, Any],
    pending: list[str],
    now: datetime,
) -> tuple[str, dict[str, Any]]:
    params: dict[str, Any] = {}
    clauses = []
    identities = []
    if canonical.creators:
        identities.append("creator IN (SELECT value FROM json_each(:creators))")
        params["creators"] = json.dumps(expand_creator_terms(canonical.creators, catalog=catalog))
    if canonical.organizations:
        identities.append(
            "EXISTS (SELECT 1 FROM json_each(organizations) WHERE value IN "
            "(SELECT value FROM json_each(:organizations)))"
        )
        params["organizations"] = json.dumps(canonical.organizations)
    if identities:
        clauses.append("(" + " OR ".join(identities) + ")")
    if canonical.source_types:
        clauses.append("source_type IN (SELECT value FROM json_each(:sources))")
        params["sources"] = json.dumps(canonical.source_types)
    if canonical.series:
        clauses.append(
            "EXISTS (SELECT 1 FROM json_each(series_ids) WHERE value IN (SELECT value FROM json_each(:series)))"
        )
        params["series"] = json.dumps(canonical.series)
    if pending:
        clauses.append("item_id NOT IN (SELECT value FROM json_each(:pending))")
        params["pending"] = json.dumps(pending)
    start, end = time_bounds(canonical.time_range, now)
    if start is not None or end is not None:
        # DocumentBuilder uses 0 for unknown publication dates.
        clauses.append("published_at_ts != 0")
    if start is not None:
        clauses.append("published_at_ts >= :start")
        params["start"] = start
    if end is not None:
        clauses.append("published_at_ts <= :end")
        params["end"] = end
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def _best_fields(
    conn: sqlite3.Connection,
    text: str,
    weights: tuple[float, float, float],
) -> dict[int, float]:
    # Bound OR expressions and quote even operator-like tokens, e.g. AND and NEAR.
    if not text:
        return {}
    terms = list(dict.fromkeys(tokenize(text).split()))[:128]
    if not terms:
        return {}
    expression = " OR ".join(f'"{term}"' for term in terms)
    scores: dict[int, float] = {}
    for column, weight in zip(("headtext", "abstracttext", "extra"), weights):
        matches = conn.execute(
            "SELECT rowid, -bm25(card_fts) FROM card_fts WHERE card_fts MATCH ?",
            (f"{column} : ({expression})",),
        )
        for card_id, score in matches:
            scores[card_id] = max(scores.get(card_id, 0.0), weight * score)
    return scores


def _lexical_hits(
    conn: sqlite3.Connection,
    canonical: CanonicalQuery,
    query: str,
    where: str,
    params: dict[str, Any],
    now: datetime,
    limit: int,
) -> list[tuple[int, float]]:
    if limit <= 0:
        return []
    primary = " ".join(canonical.primary_topics).strip()
    if not (primary or canonical.secondary_topics or canonical.intent_terms):
        primary = query.strip()
    required = _best_fields(conn, primary, (8, 5, 0.8)) if primary else None
    if required is not None and not required:
        return []
    secondary = _best_fields(conn, " ".join(canonical.secondary_topics), (3, 2, 0.5))
    intent = _best_fields(conn, " ".join(canonical.intent_terms), (1, 1, 0.5))

    focus = "0"
    if canonical.focus_types:
        focus = "EXISTS (SELECT 1 FROM json_each(types) WHERE value IN (SELECT value FROM json_each(:focus)))"
        params = {**params, "focus": json.dumps(canonical.focus_types)}

    half_life = _decay_seconds(canonical.time_range)
    origin = now.timestamp()
    # Leave row order unconstrained so SQLite can scan the covering metadata index.
    rows = conn.execute(f"SELECT id, published_at_ts, {focus} FROM cards{where}", params)

    def candidates() -> Iterator[tuple[int, float, int]]:
        for card_id, timestamp, focused in rows:
            score = required.get(card_id) if required is not None else 1.0
            if score is None:
                continue
            score += secondary.get(card_id, 0.0) + intent.get(card_id, 0.0) + 1.5 * focused
            if timestamp and half_life:
                score *= 0.5 ** (((origin - timestamp) / half_life) ** 2)
            yield card_id, score, timestamp

    sort = list(canonical.sort)
    if not any(clause.field == "relevance" for clause in sort):
        sort.append(SortClause("relevance", "desc"))

    def sort_key(row: tuple[int, float, int]) -> tuple[float, ...]:
        card_id, score, timestamp = row
        key = []
        for clause in sort:
            if clause.field == "published_at" and not timestamp:
                key.append(float("inf"))
            else:
                value = score if clause.field == "relevance" else timestamp
                key.append(value if clause.order == "asc" else -value)
        return (*key, card_id)

    ranked = heapq.nsmallest(limit, candidates(), key=sort_key)
    return [(card_id, score) for card_id, score, _ in ranked]


def _vector_hits(
    conn: sqlite3.Connection,
    query_vector: list[float],
    where: str,
    params: dict[str, Any],
    limit: int,
) -> list[tuple[int, float]]:
    query = np.asarray(query_vector, dtype=np.float64)
    norm = np.linalg.norm(query)
    if query.ndim != 1 or not np.isfinite(norm) or norm == 0:
        raise ValueError("Expected a nonzero, finite query vector")
    query = query / norm

    # A full scan reads the vector table in storage order, without touching card payloads.
    sql = "SELECT card_id, embedding FROM vectors"
    if where:
        sql += f" WHERE card_id IN (SELECT id FROM cards{where})"
    cursor = conn.execute(sql + " ORDER BY card_id", params)

    def candidates() -> Iterator[tuple[int, float]]:
        while rows := cursor.fetchmany(1024):
            if any(len(blob) != query.size * 4 for _, blob in rows):
                raise ValueError("Stored vector dimension differs from query dimension")
            matrix = np.frombuffer(b"".join(blob for _, blob in rows), dtype="<f4").reshape(len(rows), -1)
            # Accumulate in float64 to avoid over/underflow when squaring float32 values.
            norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix, dtype=np.float64))
            similarities = np.einsum("ij,j->i", matrix, query) / norms
            for row, score in zip(rows, similarities):
                yield row[0], float(score)

    return heapq.nlargest(limit, candidates(), key=itemgetter(1))


def _decay_seconds(time_range: TimeRange) -> int | None:
    if time_range.gte or time_range.lte:
        return None
    if time_range.preset in {"recent", "latest"}:
        scale = RECENT_DECAY_SCALE
    elif time_range.preset is None:
        scale = DEFAULT_DECAY_SCALE
    else:
        return None
    return int(scale.removesuffix("d")) * 86400


def time_bounds(time_range: TimeRange, now: datetime) -> tuple[int | None, int | None]:
    """Inclusive bounds in UTC seconds, with calendar boundaries defined in Shanghai."""
    if time_range.gte or time_range.lte:
        return (
            _query_time_bound(time_range.gte, end_of_day=False),
            _query_time_bound(time_range.lte, end_of_day=True),
        )
    today = now.astimezone(QUERY_TIME_ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    preset = time_range.preset
    if preset in {"recent", "latest"}:
        start = today - timedelta(days=RECENT_HARD_FILTER_DAYS)
    elif preset == "yesterday":
        start, now = today - timedelta(days=1), today - timedelta(seconds=1)
    elif preset == "last_week":
        start, now = monday - timedelta(weeks=1), monday - timedelta(seconds=1)
    elif preset == "this_week":
        start = monday
    elif preset == "this_month":
        start = today.replace(day=1)
    else:
        return None, None
    return int(start.timestamp()), int(now.timestamp())


def _query_time_bound(value: str | None, *, end_of_day: bool) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        day = date.fromisoformat(text)
    except ValueError:
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            instant = datetime.fromisoformat(text)
        except ValueError:
            return None
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
    else:
        # published_at_ts stores whole seconds, so an inclusive day ends at 23:59:59.
        wall_time = time(23, 59, 59) if end_of_day else time.min
        instant = datetime.combine(day, wall_time, QUERY_TIME_ZONE)
    return int(instant.timestamp())


def expand_creator_terms(creators: list[str], *, catalog: dict[str, Any] | None = None) -> list[str]:
    terms: list[str] = []
    for creator in creators:
        if creator and creator not in terms:
            terms.append(creator)
    entries = (catalog or {}).get("creators_catalog") or []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        display_name = str(entry.get("display_name") or "").strip()
        aliases = _string_list(entry.get("aliases"))
        if display_name in creators or any(alias in creators for alias in aliases):
            for value in [display_name, *aliases]:
                if value and value not in terms:
                    terms.append(value)
    return terms
