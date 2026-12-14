from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from typing import Any

from ..query_schema import QUERY_TIME_ZONE, CanonicalQuery
from .embedding_identity import EMBEDDING_SPACE_FIELD
from .utils import DEFAULT_DECAY_SCALE, RECENT_DECAY_SCALE, RECENT_HARD_FILTER_DAYS, _string_list


def build_search_request(
    *,
    query: str,
    canonical: CanonicalQuery,
    limit: int | None,
    catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    page_size = int(limit or canonical.limit_items or 10)
    query_filters = filters(canonical, catalog=catalog)
    primary_query = multi_match(
        canonical.primary_topics,
        fallback=[query] if not canonical.secondary_topics and not canonical.intent_terms else [],
        fields=[
            "topic^8",
            "canonical_terms^8",
            "title^6",
            "canonical_title^6",
            "summary^5",
            "details^0.8",
            "tables_text^0.6",
            "instruments^4",
            "entities^4",
            "doc_summary^2",
            "surface_terms^1.5",
            "search_text^0.5",
        ],
    )
    secondary_query = multi_match(
        canonical.secondary_topics,
        fields=[
            "topic^3",
            "canonical_terms^3",
            "summary^2",
            "details^0.5",
            "tables_text^0.4",
            "instruments^2",
            "entities^2",
            "doc_summary",
            "surface_terms",
            "search_text^0.5",
        ],
    )
    intent_query = multi_match(
        canonical.intent_terms,
        fields=[
            "topic",
            "summary",
            "doc_summary",
            "search_text^0.5",
        ],
    )
    must: list[dict[str, Any]] = []
    if primary_query:
        must.append(primary_query)
    should: list[dict[str, Any]] = []
    if secondary_query:
        should.append(secondary_query)
    if intent_query:
        should.append(intent_query)
    if canonical.focus_types:
        should.append({"terms": {"types": canonical.focus_types, "boost": 1.5}})
    base_query = {
        "bool": {
            "must": must or [{"match_all": {}}],
            "filter": query_filters,
            "should": should,
        }
    }
    decay = time_decay(canonical)
    body: dict[str, Any] = {
        "size": max(page_size * 5, 50),
        "query": apply_time_decay(base_query, decay=decay),
        "highlight": {
            "fields": {
                "topic": {},
                "summary": {},
                "details": {},
                "tables_text": {},
                "canonical_terms": {},
                "surface_terms": {},
                "doc_summary": {},
            }
        },
        "_source": {"excludes": []},
    }
    sort: list[dict[str, Any]] = []
    for clause in canonical.sort:
        if clause.field == "relevance":
            sort.append({"_score": {"order": clause.order}})
        elif clause.field == "published_at":
            sort.append({"published_at_ts": {"order": clause.order, "missing": "_last"}})
    if not any("_score" in row for row in sort):
        sort.append({"_score": {"order": "desc"}})
    body["sort"] = sort
    return body


def build_schema_filtered_candidate_request(
    *,
    canonical: CanonicalQuery,
    catalog: dict[str, Any] | None,
    size: int,
) -> dict[str, Any]:
    """Fetch only documents that satisfy parser-derived metadata/time filters."""
    return {
        "size": size,
        "query": {
            "bool": {
                "filter": filters(canonical, catalog=catalog),
                "must": [{"match_all": {}}],
            }
        },
        "_source": {"excludes": []},
        "sort": [{"published_at_ts": {"order": "desc", "missing": "_last"}}],
    }


def build_vector_search_request(
    *,
    canonical: CanonicalQuery,
    catalog: dict[str, Any] | None,
    query_vector: list[float],
    embedding_space_id: str,
    size: int,
) -> dict[str, Any]:
    query_filters = [
        *filters(canonical, catalog=catalog),
        {"exists": {"field": "embedding"}},
        {"term": {EMBEDDING_SPACE_FIELD: embedding_space_id}},
    ]
    return {
        "size": size,
        "query": {
            "script_score": {
                "query": {
                    "bool": {
                        "filter": query_filters,
                        "must": [{"match_all": {}}],
                    }
                },
                "script": {
                    "source": "cosineSimilarity(params.query_vector, 'embedding') + 1.0",
                    "params": {"query_vector": query_vector},
                },
            }
        },
        "_source": {"excludes": ["embedding"]},
    }


def redact_vector_request(request: dict[str, Any]) -> dict[str, Any]:
    redacted = json.loads(json.dumps(request, ensure_ascii=False))
    try:
        params = redacted["query"]["script_score"]["script"]["params"]
        vector = params.get("query_vector") or []
        params["query_vector"] = f"<{len(vector)} floats>"
    except (KeyError, TypeError, AttributeError):
        pass
    return redacted


def multi_match(terms: list[str], *, fields: list[str], fallback: list[str] | None = None) -> dict[str, Any] | None:
    query_text = " ".join(_string_list(terms)).strip() or " ".join(_string_list(fallback or [])).strip()
    if not query_text:
        return None
    return {
        "multi_match": {
            "query": query_text,
            "fields": fields,
            "type": "best_fields",
            "operator": "or",
        }
    }


def time_decay(canonical: CanonicalQuery) -> dict[str, Any] | None:
    if canonical.time_range.gte or canonical.time_range.lte:
        return None
    preset = canonical.time_range.preset
    if preset in {"recent", "latest"}:
        scale = RECENT_DECAY_SCALE
    elif preset is None:
        scale = DEFAULT_DECAY_SCALE
    else:
        return None
    return {
        "field": "published_at",
        "origin": "now",
        "scale": scale,
        "decay": 0.5,
    }


def apply_time_decay(query: dict[str, Any], *, decay: dict[str, Any] | None) -> dict[str, Any]:
    if not decay:
        return query
    return {
        "function_score": {
            "query": query,
            "functions": [
                {
                    "gauss": {
                        decay["field"]: {
                            "origin": decay["origin"],
                            "scale": decay["scale"],
                            "decay": decay["decay"],
                        }
                    }
                }
            ],
            "score_mode": "multiply",
            "boost_mode": "multiply",
        }
    }


def filters(canonical: CanonicalQuery, *, catalog: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    query_filters: list[dict[str, Any]] = []
    identity_filter = _identity_filter(canonical, catalog=catalog)
    if identity_filter:
        query_filters.append(identity_filter)
    if canonical.source_types:
        query_filters.append({"terms": {"source_type": canonical.source_types}})
    if canonical.series:
        query_filters.append({"terms": {"series_ids": canonical.series}})
    preset_filter = preset_time_filter(canonical)
    if preset_filter:
        query_filters.append(preset_filter)
    range_filter: dict[str, Any] = {}
    gte_ts = _query_time_bound(canonical.time_range.gte, end_of_day=False)
    lte_ts = _query_time_bound(canonical.time_range.lte, end_of_day=True)
    if gte_ts is not None:
        range_filter["gte"] = gte_ts
    if lte_ts is not None:
        range_filter["lte"] = lte_ts
    if range_filter:
        query_filters.append({"range": {"published_at_ts": range_filter}})
    return query_filters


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


def _identity_filter(canonical: CanonicalQuery, *, catalog: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Build the target identity filter.

    Creator and organization are both user-facing identity targets. Treating them
    as separate bool.filter clauses makes queries like "A 和 B 最近..." require a
    single document to belong to both identities. That is too strict for multi-
    target discovery. Source type, series and time remain hard AND filters.
    """

    identity_should: list[dict[str, Any]] = []
    if canonical.creators:
        identity_should.append({"terms": {"creator": expand_creator_terms(canonical.creators, catalog=catalog)}})
    if canonical.organizations:
        identity_should.append({"terms": {"organizations": canonical.organizations}})
    if not identity_should:
        return None
    if len(identity_should) == 1:
        return identity_should[0]
    return {"bool": {"should": identity_should, "minimum_should_match": 1}}


def preset_time_filter(canonical: CanonicalQuery) -> dict[str, Any] | None:
    if canonical.time_range.gte or canonical.time_range.lte:
        return None
    preset = canonical.time_range.preset
    if preset in {"recent", "latest"}:
        bounds = {"gte": f"now-{RECENT_HARD_FILTER_DAYS}d/d", "lte": "now"}
    elif preset == "yesterday":
        bounds = {"gte": "now-1d/d", "lt": "now/d"}
    elif preset == "last_week":
        bounds = {"gte": "now-1w/w", "lt": "now/w"}
    elif preset == "this_week":
        bounds = {"gte": "now/w", "lte": "now"}
    elif preset == "this_month":
        bounds = {"gte": "now/M", "lte": "now"}
    else:
        return None
    return {"range": {"published_at": {**bounds, "time_zone": QUERY_TIME_ZONE.key}}}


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
