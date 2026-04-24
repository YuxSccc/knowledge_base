from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any

import httpx

from .config import AppPaths, Settings
from .db import Database
from .note_adapter import is_v2_structured_note
from .query_parser_llm import RemoteOneShotQuerySchemaParser
from .query_schema import CanonicalQuery


def _to_ts(value: str | None) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if "T" not in text:
            parsed = datetime.combine(date.fromisoformat(text[:10]), time.min)
        else:
            parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _join_search_text(values: list[Any]) -> str:
    parts: list[str] = []
    for value in values:
        if isinstance(value, list):
            parts.extend(str(item).strip() for item in value if str(item).strip())
        else:
            text = str(value or "").strip()
            if text:
                parts.append(text)
    return "\n".join(parts)


@dataclass(frozen=True)
class ElasticsearchTopicCardDocument:
    id: str
    item_id: str
    payload: dict[str, Any]


class ElasticsearchDocumentBuilder:
    def __init__(self, *, db: Database) -> None:
        self.db = db

    def build(self, item: dict[str, Any]) -> list[ElasticsearchTopicCardDocument]:
        note = self.db.get_normalized_note(str(item["item_id"]))
        if not note or note.get("status") != "succeeded":
            return []
        note_json = note.get("note_json")
        if not is_v2_structured_note(note_json):
            return []

        item_id = str(item["item_id"])
        series_rows = _dict_list(note_json.get("series"))
        series_ids = _string_list([row.get("id") for row in series_rows])
        series_names = _string_list([row.get("name") for row in series_rows])
        organizations = _string_list(note_json.get("organizations"))
        published_at = str(item.get("source_published_at") or note_json.get("published_at") or "")
        common = {
            "item_id": item_id,
            "title": str(item.get("title") or note_json.get("title") or ""),
            "canonical_title": str(note_json.get("canonical_title") or item.get("title") or ""),
            "creator": str(item.get("creator_name") or note_json.get("creator") or ""),
            "organizations": organizations,
            "source_type": str(item.get("source_type") or note_json.get("source_type") or ""),
            "source_url": str(item.get("source_url") or note_json.get("source_url") or ""),
            "published_at": published_at,
            "published_at_ts": _to_ts(published_at) or 0,
            "series_ids": series_ids,
            "series_names": series_names,
            "source_shape": str(note_json.get("source_shape") or ""),
            "coverage_density": str(note_json.get("coverage_density") or ""),
            "time_sensitivity": str(note_json.get("time_sensitivity") or ""),
            "doc_description": str(note_json.get("doc_description") or ""),
            "doc_summary": str(note_json.get("doc_summary") or ""),
            "primary_topics": _string_list(note_json.get("primary_topics")),
            "secondary_topics": _string_list(note_json.get("secondary_topics")),
            "doc_canonical_terms": _string_list(note_json.get("canonical_terms")),
            "doc_surface_terms": _string_list(note_json.get("surface_terms")),
        }
        documents: list[ElasticsearchTopicCardDocument] = []
        for index, card in enumerate(_dict_list(note_json.get("topic_cards")), start=1):
            details = _string_list(card.get("details"))
            canonical_terms = _string_list(card.get("canonical_terms"))
            surface_terms = _string_list(card.get("surface_terms"))
            instruments = _string_list(card.get("instruments"))
            entities = _string_list(card.get("entities"))
            payload = {
                **common,
                "card_index": index,
                "topic": str(card.get("topic") or ""),
                "types": _string_list(card.get("types")),
                "summary": str(card.get("summary") or ""),
                "details": details,
                "canonical_terms": canonical_terms,
                "surface_terms": surface_terms,
                "instruments": instruments,
                "entities": entities,
                "time_horizon": str(card.get("time_horizon") or ""),
                "evidence_refs": _string_list(card.get("evidence_refs")),
            }
            payload["search_text"] = _join_search_text(
                [
                    payload["topic"],
                    payload["summary"],
                    details,
                    canonical_terms,
                    surface_terms,
                    instruments,
                    entities,
                ]
            )
            documents.append(
                ElasticsearchTopicCardDocument(
                    id=f"{item_id}::card::{index}",
                    item_id=item_id,
                    payload=payload,
                )
            )
        return documents


class ElasticsearchClient:
    def __init__(self, *, settings: Settings) -> None:
        self.base_url = settings.es_url.rstrip("/")
        self.index = settings.es_index
        self.timeout = settings.es_timeout_seconds
        self.headers = {"Content-Type": "application/json"}
        if settings.es_api_key:
            self.headers["Authorization"] = f"ApiKey {settings.es_api_key}"
        self.auth: tuple[str, str] | None = None
        if settings.es_username or settings.es_password:
            self.auth = (settings.es_username, settings.es_password)

    def ensure_index(self) -> None:
        response = httpx.get(f"{self.base_url}/{self.index}", headers=self.headers, auth=self.auth, timeout=self.timeout)
        if response.status_code == 200:
            return
        if response.status_code != 404:
            response.raise_for_status()
        self.create_index()

    def recreate_index(self) -> None:
        self.delete_index(ignore_missing=True)
        self.create_index()

    def create_index(self) -> None:
        response = httpx.put(
            f"{self.base_url}/{self.index}",
            headers=self.headers,
            auth=self.auth,
            json=_index_body(),
            timeout=self.timeout,
        )
        if response.status_code not in {200, 201}:
            response.raise_for_status()

    def delete_index(self, *, ignore_missing: bool = False) -> None:
        response = httpx.delete(f"{self.base_url}/{self.index}", headers=self.headers, auth=self.auth, timeout=self.timeout)
        if response.status_code == 404 and ignore_missing:
            return
        response.raise_for_status()

    def index_document(self, document: ElasticsearchTopicCardDocument) -> dict[str, Any]:
        response = httpx.put(
            f"{self.base_url}/{self.index}/_doc/{document.id}",
            headers=self.headers,
            auth=self.auth,
            json=document.payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def delete_items(self, item_ids: list[str]) -> dict[str, Any]:
        if not item_ids:
            return {"deleted": 0}
        response = httpx.post(
            f"{self.base_url}/{self.index}/_delete_by_query",
            headers=self.headers,
            auth=self.auth,
            json={"query": {"terms": {"item_id": item_ids}}, "refresh": True},
            timeout=self.timeout,
        )
        if response.status_code == 404:
            return {"deleted": 0, "reason": "missing_index"}
        response.raise_for_status()
        return response.json()

    def search(self, body: dict[str, Any]) -> dict[str, Any]:
        response = httpx.post(
            f"{self.base_url}/{self.index}/_search",
            headers=self.headers,
            auth=self.auth,
            json=body,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()


class ElasticsearchIndexService:
    def __init__(self, *, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.paths = paths
        self.settings = settings
        self.db = db
        self.builder = ElasticsearchDocumentBuilder(db=db)

    def index_items(self, items: list[dict[str, Any]], *, recreate: bool = False) -> list[dict[str, Any]]:
        client = ElasticsearchClient(settings=self.settings)
        if recreate:
            client.recreate_index()
        else:
            client.ensure_index()
        results: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            documents = self.builder.build(item)
            if not documents:
                results.append({"item_id": item_id, "status": "skipped", "reason": "missing_normalized_v2_note"})
                continue
            delete_result = client.delete_items([item_id])
            indexed = 0
            for document in documents:
                client.index_document(document)
                indexed += 1
            results.append(
                {
                    "item_id": item_id,
                    "status": "indexed",
                    "documents": indexed,
                    "deleted_old_documents": delete_result.get("deleted", 0),
                }
            )
        return results

    def delete_items(self, items: list[dict[str, Any]] | None = None, *, delete_all: bool = False) -> dict[str, Any]:
        client = ElasticsearchClient(settings=self.settings)
        if delete_all:
            client.delete_index(ignore_missing=True)
            return {"status": "deleted", "scope": "all"}
        item_ids = [str(item["item_id"]) for item in items or []]
        result = client.delete_items(item_ids)
        return {"status": "deleted", "item_ids": item_ids, "result": result}


class ElasticsearchRetrievalService:
    def __init__(self, *, root: Any, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db

    def retrieve(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        parser = RemoteOneShotQuerySchemaParser(root=self.root, paths=self.paths, settings=self.settings)
        parse_artifact = parser.parse(query)
        canonical = CanonicalQuery.from_dict(parse_artifact.validated_schema)
        request = self._build_search_request(query=query, canonical=canonical, limit=limit)
        raw = ElasticsearchClient(settings=self.settings).search(request)
        hits = self._normalize_hits(raw=raw, canonical=canonical)
        grouped = self._group_by_item(hits, limit=int(limit or canonical.limit_items or 10))
        return {
            "query": query,
            "schema": canonical.to_dict(),
            "parser": parse_artifact.to_dict(),
            "retrieval_plan": {"engine": "elasticsearch", "request": request},
            "es_raw_response": raw,
            "hits": hits,
            "grouped_hits": grouped,
        }

    def _build_search_request(self, *, query: str, canonical: CanonicalQuery, limit: int | None) -> dict[str, Any]:
        page_size = int(limit or canonical.limit_items or 10)
        query_text = " ".join(canonical.topics).strip() or query
        filters = self._filters(canonical)
        must: list[dict[str, Any]] = []
        if query_text.strip():
            must.append(
                {
                    "multi_match": {
                        "query": query_text,
                        "fields": [
                            "topic^5",
                            "canonical_terms^5",
                            "title^4",
                            "canonical_title^4",
                            "summary^3",
                            "details^3",
                            "instruments^3",
                            "entities^3",
                            "doc_summary^2",
                            "surface_terms^1.5",
                            "search_text",
                        ],
                        "type": "best_fields",
                        "operator": "or",
                    }
                }
            )
        should: list[dict[str, Any]] = []
        if canonical.focus_types:
            should.append({"terms": {"types": canonical.focus_types, "boost": 1.5}})
        body: dict[str, Any] = {
            "size": max(page_size * 5, 50),
            "query": {
                "bool": {
                    "must": must or [{"match_all": {}}],
                    "filter": filters,
                    "should": should,
                }
            },
            "highlight": {
                "fields": {
                    "topic": {},
                    "summary": {},
                    "details": {},
                    "canonical_terms": {},
                    "surface_terms": {},
                    "doc_summary": {},
                }
            },
            "_source": {"excludes": []},
        }
        sort = [{"_score": {"order": "desc"}}]
        if any(clause.field == "published_at" and clause.order == "desc" for clause in canonical.sort):
            sort.append({"published_at_ts": {"order": "desc", "missing": "_last"}})
        elif any(clause.field == "published_at" and clause.order == "asc" for clause in canonical.sort):
            sort.append({"published_at_ts": {"order": "asc", "missing": "_last"}})
        body["sort"] = sort
        return body

    def _filters(self, canonical: CanonicalQuery) -> list[dict[str, Any]]:
        filters: list[dict[str, Any]] = []
        if canonical.creators:
            filters.append({"terms": {"creator": canonical.creators}})
        if canonical.organizations:
            filters.append({"terms": {"organizations": canonical.organizations}})
        if canonical.source_types:
            filters.append({"terms": {"source_type": canonical.source_types}})
        if canonical.series:
            filters.append({"terms": {"series_ids": canonical.series}})
        range_filter: dict[str, Any] = {}
        gte_ts = _to_ts(canonical.time_range.gte)
        lte_ts = _to_ts(canonical.time_range.lte)
        if gte_ts is not None:
            range_filter["gte"] = gte_ts
        if lte_ts is not None:
            range_filter["lte"] = lte_ts
        if range_filter:
            filters.append({"range": {"published_at_ts": range_filter}})
        return filters

    def _normalize_hits(self, *, raw: dict[str, Any], canonical: CanonicalQuery) -> list[dict[str, Any]]:
        rows = ((raw.get("hits") or {}).get("hits") or []) if isinstance(raw, dict) else []
        hits: list[dict[str, Any]] = []
        for row in rows:
            source = row.get("_source") or {}
            text_blob = json.dumps(source, ensure_ascii=False)
            matched_terms = [term for term in canonical.topics if term and term in text_blob]
            hits.append(
                {
                    "item_id": source.get("item_id") or "",
                    "card_index": source.get("card_index"),
                    "topic": source.get("topic") or "",
                    "score": row.get("_score") or 0,
                    "title": source.get("canonical_title") or source.get("title") or "",
                    "creator": source.get("creator") or "",
                    "published_at": source.get("published_at") or "",
                    "series": source.get("series_names") or [],
                    "source_url": source.get("source_url") or "",
                    "summary": source.get("summary") or "",
                    "details": source.get("details") or [],
                    "matched_terms": matched_terms,
                    "highlight": row.get("highlight") or {},
                    "metadata": {
                        "organizations": source.get("organizations") or [],
                        "source_type": source.get("source_type") or "",
                        "types": source.get("types") or [],
                        "canonical_terms": source.get("canonical_terms") or [],
                        "surface_terms": source.get("surface_terms") or [],
                    },
                }
            )
        return hits

    def _group_by_item(self, hits: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for hit in hits:
            item_id = str(hit.get("item_id") or "")
            if not item_id:
                continue
            group = grouped.setdefault(
                item_id,
                {
                    "item_id": item_id,
                    "title": hit.get("title") or "",
                    "creator": hit.get("creator") or "",
                    "published_at": hit.get("published_at") or "",
                    "series": hit.get("series") or [],
                    "source_url": hit.get("source_url") or "",
                    "score": 0.0,
                    "cards": [],
                },
            )
            group["score"] = max(float(group["score"]), float(hit.get("score") or 0))
            if len(group["cards"]) < 3:
                group["cards"].append(hit)
        ordered = sorted(grouped.values(), key=lambda row: float(row.get("score") or 0), reverse=True)
        return ordered[:limit]


def _index_body() -> dict[str, Any]:
    keyword_fields = [
        "item_id",
        "creator",
        "organizations",
        "source_type",
        "series_ids",
        "series_names",
        "source_shape",
        "coverage_density",
        "time_sensitivity",
        "types",
    ]
    text_fields = [
        "title",
        "canonical_title",
        "doc_description",
        "doc_summary",
        "primary_topics",
        "secondary_topics",
        "doc_canonical_terms",
        "doc_surface_terms",
        "topic",
        "summary",
        "details",
        "canonical_terms",
        "surface_terms",
        "instruments",
        "entities",
        "time_horizon",
        "evidence_refs",
        "search_text",
    ]
    properties: dict[str, Any] = {field: {"type": "keyword"} for field in keyword_fields}
    properties.update({field: {"type": "text"} for field in text_fields})
    properties.update(
        {
            "source_url": {"type": "keyword", "index": False},
            "published_at": {"type": "date", "ignore_malformed": True},
            "published_at_ts": {"type": "long"},
            "card_index": {"type": "long"},
        }
    )
    return {
        "settings": {
            "number_of_shards": 1,
            "number_of_replicas": 0,
        },
        "mappings": {
            "dynamic": "strict",
            "properties": properties,
        },
    }
