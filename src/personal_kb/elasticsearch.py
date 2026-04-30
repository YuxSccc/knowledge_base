from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any

import httpx

from .config import AppPaths, Settings
from .db import Database
from .note_adapter import is_supported_structured_note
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


def _tables_text(tables: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for table in tables:
        title = str(table.get("title") or "").strip()
        if title:
            parts.append(f"表格: {title}")
        columns = _string_list(table.get("columns"))
        if columns:
            parts.append("列: " + " | ".join(columns))
        for row in table.get("rows") or []:
            if isinstance(row, list):
                values = [str(cell or "").strip() for cell in row if str(cell or "").strip()]
            elif isinstance(row, dict):
                values = [str(cell or "").strip() for cell in row.values() if str(cell or "").strip()]
            else:
                values = []
            if values:
                parts.append(" | ".join(values))
        notes = str(table.get("notes") or "").strip()
        if notes:
            parts.append(notes)
    return "\n".join(parts)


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


def _document_ranking_text(payload: dict[str, Any]) -> str:
    return _join_search_text(
        [
            f"标题: {payload.get('canonical_title') or payload.get('title') or ''}",
            f"作者: {payload.get('creator') or ''}",
            f"发布时间: {payload.get('published_at') or ''}",
            f"系列: {'；'.join(_string_list(payload.get('series_names')))}",
            f"主题: {payload.get('topic') or ''}",
            f"摘要: {payload.get('summary') or ''}",
            ["标准词: " + item for item in _string_list(payload.get("canonical_terms"))],
            ["表层词: " + item for item in _string_list(payload.get("surface_terms"))],
            ["工具/资产: " + item for item in _string_list(payload.get("instruments"))],
            ["实体: " + item for item in _string_list(payload.get("entities"))],
        ]
    )[:4000]


GENERIC_QUERY_TOPICS = {
    "价格",
    "观点",
    "看法",
    "判断",
    "计划",
    "配置",
    "资产配置",
    "个股观点",
    "投资",
    "投资机会",
    "机会",
    "风险",
    "市场",
    "宏观",
    "股票",
    "农产品",
    "农业",
    "大宗商品",
    "总结",
    "内容",
    "回顾",
}

RECENT_HARD_FILTER_DAYS = 45
RECENT_DECAY_SCALE = "15d"
DEFAULT_DECAY_SCALE = "90d"


@dataclass(frozen=True)
class ElasticsearchTopicCardDocument:
    id: str
    item_id: str
    payload: dict[str, Any]
    embedding_text: str


class ElasticsearchDocumentBuilder:
    def __init__(self, *, db: Database) -> None:
        self.db = db

    def build(self, item: dict[str, Any]) -> list[ElasticsearchTopicCardDocument]:
        note = self.db.get_normalized_note(str(item["item_id"]))
        if not note or note.get("status") != "succeeded":
            return []
        note_json = note.get("note_json")
        if not is_supported_structured_note(note_json):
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
            tables = _dict_list(card.get("tables"))
            tables_text = _tables_text(tables)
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
                "tables": tables,
                "tables_text": tables_text,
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
                    embedding_text=_document_ranking_text(payload),
                )
            )
        return documents


class DashScopeEmbeddingClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self.settings.embedding_api_key:
            raise RuntimeError("KB_EMBEDDING_API_KEY or KB_LLM_API_KEY is required for hybrid retrieval indexing")
        vectors: list[list[float]] = []
        url = f"{self.settings.embedding_base_url.rstrip('/')}/embeddings"
        headers = {
            "Authorization": f"Bearer {self.settings.embedding_api_key}",
            "Content-Type": "application/json",
        }
        batch_size = max(1, min(int(self.settings.embedding_batch_size), 10))
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            response = httpx.post(
                url,
                headers=headers,
                json={
                    "model": self.settings.embedding_model,
                    "input": batch,
                    "dimensions": self.settings.embedding_dimension,
                    "encoding_format": "float",
                },
                timeout=self.settings.embedding_timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
            rows = sorted(payload.get("data") or [], key=lambda row: int(row.get("index", 0)))
            vectors.extend([row["embedding"] for row in rows])
        if len(vectors) != len(texts):
            raise RuntimeError(f"embedding response count mismatch: expected={len(texts)} actual={len(vectors)}")
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


class DashScopeRerankClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings

    def rerank(self, *, query: str, documents: list[str]) -> dict[str, Any]:
        if not documents:
            return {"output": {"results": []}, "usage": {}}
        if not self.settings.rerank_api_key:
            raise RuntimeError("KB_RERANK_API_KEY or KB_LLM_API_KEY is required for hybrid retrieval rerank")
        parameters: dict[str, Any] = {
            "top_n": self.settings.rerank_top_n,
            "instruct": self.settings.rerank_instruct,
        }
        if self.settings.rerank_return_documents:
            parameters["return_documents"] = True
        response = httpx.post(
            self.settings.rerank_url,
            headers={
                "Authorization": f"Bearer {self.settings.rerank_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.rerank_model,
                "input": {
                    "query": query,
                    "documents": documents,
                },
                "parameters": parameters,
            },
            timeout=self.settings.rerank_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()


class ElasticsearchClient:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings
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
            payload = response.json()
            properties = ((payload.get(self.index) or {}).get("mappings") or {}).get("properties") or {}
            embedding = properties.get("embedding") or {}
            if embedding.get("type") != "dense_vector" or int(embedding.get("dims") or 0) != int(self.settings.embedding_dimension):
                raise RuntimeError(
                    "Elasticsearch index mapping is missing the current embedding field; "
                    "run `./kb index --recreate` to rebuild the index"
                )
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
            json=_index_body(
                text_analyzer=self.settings.es_text_analyzer,
                embedding_dimension=self.settings.embedding_dimension,
            ),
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

    def get_item_documents(self, item_id: str) -> list[dict[str, Any]]:
        response = httpx.post(
            f"{self.base_url}/{self.index}/_search",
            headers=self.headers,
            auth=self.auth,
            json={
                "size": 1000,
                "query": {"term": {"item_id": item_id}},
                "_source": {"excludes": ["embedding"]},
                "sort": [{"card_index": {"order": "asc"}}],
            },
            timeout=self.timeout,
        )
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return list(((response.json().get("hits") or {}).get("hits") or []))

    def delete_items(self, item_ids: list[str]) -> dict[str, Any]:
        if not item_ids:
            return {"deleted": 0}
        response = httpx.post(
            f"{self.base_url}/{self.index}/_delete_by_query?refresh=true",
            headers=self.headers,
            auth=self.auth,
            json={"query": {"terms": {"item_id": item_ids}}},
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
        self.embedding_client = DashScopeEmbeddingClient(settings=settings)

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
                results.append({"item_id": item_id, "status": "skipped", "reason": "missing_supported_normalized_note"})
                continue
            if not recreate and self._item_documents_are_current(client, item_id=item_id, documents=documents):
                results.append(
                    {
                        "item_id": item_id,
                        "status": "skipped",
                        "reason": "already_indexed",
                        "documents": len(documents),
                    }
                )
                continue
            vectors = self.embedding_client.embed_texts([document.embedding_text for document in documents])
            embedded_documents: list[ElasticsearchTopicCardDocument] = []
            for document, vector in zip(documents, vectors):
                payload = {**document.payload, "embedding": vector}
                embedded_documents.append(
                    ElasticsearchTopicCardDocument(
                        id=document.id,
                        item_id=document.item_id,
                        payload=payload,
                        embedding_text=document.embedding_text,
                    )
                )
            delete_result = client.delete_items([item_id])
            indexed = 0
            for document in embedded_documents:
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

    def _item_documents_are_current(
        self,
        client: ElasticsearchClient,
        *,
        item_id: str,
        documents: list[ElasticsearchTopicCardDocument],
    ) -> bool:
        existing_hits = client.get_item_documents(item_id)
        if not isinstance(existing_hits, list):
            existing_hits = []
        if len(existing_hits) != len(documents):
            return False
        existing_by_id = {str(hit.get("_id") or ""): (hit.get("_source") or {}) for hit in existing_hits}
        if set(existing_by_id) != {document.id for document in documents}:
            return False
        for document in documents:
            source = existing_by_id.get(document.id) or {}
            for key, value in document.payload.items():
                if source.get(key) != value:
                    return False
        return True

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
        self.embedding_client = DashScopeEmbeddingClient(settings=settings)
        self.rerank_client = DashScopeRerankClient(settings=settings)

    def retrieve(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        parser = RemoteOneShotQuerySchemaParser(root=self.root, paths=self.paths, settings=self.settings)
        parse_artifact = parser.parse(query)
        canonical = CanonicalQuery.from_dict(parse_artifact.validated_schema)
        catalog = getattr(parse_artifact, "catalog", {})
        client = ElasticsearchClient(settings=self.settings)
        bm25_request = self._build_search_request(
            query=query,
            canonical=canonical,
            limit=limit,
            catalog=catalog,
        )
        bm25_request["size"] = self.settings.retrieval_bm25_candidates
        bm25_raw = client.search(bm25_request)
        bm25_hits = self._normalize_hits(raw=bm25_raw, canonical=canonical, retrieval_source="bm25")

        query_vector = self.embedding_client.embed_query(query)
        vector_request = self._build_vector_search_request(
            canonical=canonical,
            catalog=catalog,
            query_vector=query_vector,
            size=self.settings.retrieval_vector_candidates,
        )
        vector_raw = client.search(vector_request)
        vector_hits = self._normalize_hits(raw=vector_raw, canonical=canonical, retrieval_source="vector")

        candidates = self._merge_candidates(bm25_hits, vector_hits, limit=self.settings.retrieval_rerank_candidates)
        rerank_documents = [self._rerank_text(hit) for hit in candidates]
        rerank_raw = self.rerank_client.rerank(query=query, documents=rerank_documents)
        hits = self._apply_rerank(candidates=candidates, rerank_raw=rerank_raw)
        grouped = self._group_by_item(hits, canonical=canonical, limit=int(limit or canonical.limit_items or 10))
        answerability = self._assess_answerability(
            raw={"hits": {"total": {"value": max(len(bm25_hits), len(vector_hits))}}},
            hits=hits,
            grouped=grouped,
            canonical=canonical,
        )
        return {
            "query": query,
            "schema": canonical.to_dict(),
            "parser": parse_artifact.to_dict(),
            "retrieval_plan": {
                "engine": "elasticsearch_hybrid",
                "bm25_request": bm25_request,
                "vector_request": self._redact_vector_request(vector_request),
                "rrf_candidates": [
                    {
                        "doc_id": hit.get("doc_id"),
                        "item_id": hit.get("item_id"),
                        "card_index": hit.get("card_index"),
                        "candidate_sources": hit.get("candidate_sources") or [],
                        "rrf_score": hit.get("rrf_score"),
                    }
                    for hit in candidates
                ],
                "rerank_request": {
                    "model": self.settings.rerank_model,
                    "top_n": self.settings.rerank_top_n,
                    "candidate_doc_ids": [hit.get("doc_id") for hit in candidates],
                },
            },
            "es_raw_response": {"bm25": bm25_raw, "vector": vector_raw},
            "rerank_raw_response": rerank_raw,
            "bm25_hits": bm25_hits,
            "vector_hits": vector_hits,
            "hits": hits,
            "grouped_hits": grouped,
            "answerability": answerability,
        }

    def _build_search_request(
        self,
        *,
        query: str,
        canonical: CanonicalQuery,
        limit: int | None,
        catalog: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        page_size = int(limit or canonical.limit_items or 10)
        filters = self._filters(canonical, catalog=catalog)
        primary_query = self._multi_match(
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
        secondary_query = self._multi_match(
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
        intent_query = self._multi_match(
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
                "filter": filters,
                "should": should,
            }
        }
        decay = self._time_decay(canonical)
        body: dict[str, Any] = {
            "size": max(page_size * 5, 50),
            "query": self._apply_time_decay(base_query, decay=decay),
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

    def _build_schema_filtered_candidate_request(
        self,
        *,
        canonical: CanonicalQuery,
        catalog: dict[str, Any] | None,
        size: int,
    ) -> dict[str, Any]:
        """Fetch only documents that satisfy parser-derived metadata/time filters.

        Hybrid retrieval must apply this same filter before vector scoring; vector
        candidates should never be selected from the full corpus.
        """
        return {
            "size": size,
            "query": {
                "bool": {
                    "filter": self._filters(canonical, catalog=catalog),
                    "must": [{"match_all": {}}],
                }
            },
            "_source": {"excludes": []},
            "sort": [{"published_at_ts": {"order": "desc", "missing": "_last"}}],
        }

    def _build_vector_search_request(
        self,
        *,
        canonical: CanonicalQuery,
        catalog: dict[str, Any] | None,
        query_vector: list[float],
        size: int,
    ) -> dict[str, Any]:
        filters = [*self._filters(canonical, catalog=catalog), {"exists": {"field": "embedding"}}]
        return {
            "size": size,
            "query": {
                "script_score": {
                    "query": {
                        "bool": {
                            "filter": filters,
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

    def _redact_vector_request(self, request: dict[str, Any]) -> dict[str, Any]:
        redacted = json.loads(json.dumps(request, ensure_ascii=False))
        try:
            params = redacted["query"]["script_score"]["script"]["params"]
            vector = params.get("query_vector") or []
            params["query_vector"] = f"<{len(vector)} floats>"
        except (KeyError, TypeError, AttributeError):
            pass
        return redacted

    def _multi_match(self, terms: list[str], *, fields: list[str], fallback: list[str] | None = None) -> dict[str, Any] | None:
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

    def _time_decay(self, canonical: CanonicalQuery) -> dict[str, Any] | None:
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

    def _apply_time_decay(self, query: dict[str, Any], *, decay: dict[str, Any] | None) -> dict[str, Any]:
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

    def _filters(self, canonical: CanonicalQuery, *, catalog: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        filters: list[dict[str, Any]] = []
        if canonical.creators:
            filters.append({"terms": {"creator": self._expand_creator_terms(canonical.creators, catalog=catalog)}})
        if canonical.organizations:
            filters.append({"terms": {"organizations": canonical.organizations}})
        if canonical.source_types:
            filters.append({"terms": {"source_type": canonical.source_types}})
        if canonical.series:
            filters.append({"terms": {"series_ids": canonical.series}})
        preset_filter = self._preset_time_filter(canonical)
        if preset_filter:
            filters.append(preset_filter)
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

    def _preset_time_filter(self, canonical: CanonicalQuery) -> dict[str, Any] | None:
        if canonical.time_range.gte or canonical.time_range.lte:
            return None
        preset = canonical.time_range.preset
        if preset in {"recent", "latest"}:
            return {"range": {"published_at": {"gte": f"now-{RECENT_HARD_FILTER_DAYS}d/d", "lte": "now"}}}
        if preset == "yesterday":
            return {"range": {"published_at": {"gte": "now-1d/d", "lt": "now/d"}}}
        if preset == "last_week":
            return {"range": {"published_at": {"gte": "now-1w/w", "lt": "now/w"}}}
        if preset == "this_week":
            return {"range": {"published_at": {"gte": "now/w", "lte": "now"}}}
        if preset == "this_month":
            return {"range": {"published_at": {"gte": "now/M", "lte": "now"}}}
        return None

    def _expand_creator_terms(self, creators: list[str], *, catalog: dict[str, Any] | None = None) -> list[str]:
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

    def _normalize_hits(self, *, raw: dict[str, Any], canonical: CanonicalQuery, retrieval_source: str) -> list[dict[str, Any]]:
        rows = ((raw.get("hits") or {}).get("hits") or []) if isinstance(raw, dict) else []
        hits: list[dict[str, Any]] = []
        for row in rows:
            source = row.get("_source") or {}
            text_blob = json.dumps(source, ensure_ascii=False)
            matched_terms = [term for term in canonical.topics if term and term in text_blob]
            score = float(row.get("_score") or 0)
            hits.append(
                {
                    "doc_id": row.get("_id") or f"{source.get('item_id')}::card::{source.get('card_index')}",
                    "item_id": source.get("item_id") or "",
                    "card_index": source.get("card_index"),
                    "topic": source.get("topic") or "",
                    "score": score,
                    "raw_score": score,
                    "candidate_sources": [retrieval_source],
                    "title": source.get("canonical_title") or source.get("title") or "",
                    "creator": source.get("creator") or "",
                    "published_at": source.get("published_at") or "",
                    "published_at_ts": source.get("published_at_ts") or 0,
                    "series": source.get("series_names") or [],
                    "source_url": source.get("source_url") or "",
                    "summary": source.get("summary") or "",
                    "details": source.get("details") or [],
                    "tables": source.get("tables") or [],
                    "tables_text": source.get("tables_text") or "",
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

    def _merge_candidates(self, bm25_hits: list[dict[str, Any]], vector_hits: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
        by_doc_id: dict[str, dict[str, Any]] = {}
        for source_name, hits in [("bm25", bm25_hits), ("vector", vector_hits)]:
            for rank, hit in enumerate(hits, start=1):
                doc_id = str(hit.get("doc_id") or "")
                if not doc_id:
                    continue
                row = by_doc_id.setdefault(
                    doc_id,
                    {
                        **hit,
                        "candidate_sources": [],
                        "rrf_score": 0.0,
                        "bm25_rank": None,
                        "vector_rank": None,
                        "bm25_score": None,
                        "vector_score": None,
                    },
                )
                row["rrf_score"] = float(row.get("rrf_score") or 0.0) + 1.0 / (60 + rank)
                if source_name not in row["candidate_sources"]:
                    row["candidate_sources"].append(source_name)
                row[f"{source_name}_rank"] = rank
                row[f"{source_name}_score"] = hit.get("raw_score")
                if source_name == "bm25":
                    row.update({key: value for key, value in hit.items() if key not in {"candidate_sources"}})
        return sorted(by_doc_id.values(), key=lambda row: float(row.get("rrf_score") or 0.0), reverse=True)[:limit]

    def _apply_rerank(self, *, candidates: list[dict[str, Any]], rerank_raw: dict[str, Any]) -> list[dict[str, Any]]:
        results = ((rerank_raw.get("output") or {}).get("results") or []) if isinstance(rerank_raw, dict) else []
        hits: list[dict[str, Any]] = []
        for result in results:
            index = int(result.get("index"))
            if index < 0 or index >= len(candidates):
                continue
            hit = dict(candidates[index])
            score = float(result.get("relevance_score") or 0.0)
            hit["score"] = score
            hit["rerank_score"] = score
            hits.append(hit)
        return hits

    def _rerank_text(self, hit: dict[str, Any]) -> str:
        return _join_search_text(
            [
                f"标题: {hit.get('title') or ''}",
                f"作者: {hit.get('creator') or ''}",
                f"发布时间: {hit.get('published_at') or ''}",
                f"系列: {'；'.join(_string_list(hit.get('series')))}",
                f"主题: {hit.get('topic') or ''}",
                f"摘要: {hit.get('summary') or ''}",
                ["标准词: " + item for item in _string_list((hit.get("metadata") or {}).get("canonical_terms"))],
                ["表层词: " + item for item in _string_list((hit.get("metadata") or {}).get("surface_terms"))],
            ]
        )

    def _group_by_item(self, hits: list[dict[str, Any]], *, canonical: CanonicalQuery, limit: int) -> list[dict[str, Any]]:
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
                    "published_at_ts": hit.get("published_at_ts") or 0,
                    "series": hit.get("series") or [],
                    "source_url": hit.get("source_url") or "",
                    "score": 0.0,
                    "cards": [],
                },
            )
            group["score"] = max(float(group["score"]), float(hit.get("score") or 0))
            if len(group["cards"]) < 3:
                group["cards"].append(hit)
        ordered = list(grouped.values())
        specific_topics = self._specific_topics(canonical.primary_topics or canonical.topics)
        chronological_mode = canonical.mode in {"discover_recent", "series_slice_summary"} and not specific_topics
        if chronological_mode:
            ordered.sort(
                key=lambda row: (int(row.get("published_at_ts") or 0), float(row.get("score") or 0)),
                reverse=True,
            )
        else:
            ordered.sort(
                key=lambda row: (float(row.get("score") or 0), int(row.get("published_at_ts") or 0)),
                reverse=True,
            )
        return ordered[:limit]

    def _assess_answerability(
        self,
        *,
        raw: dict[str, Any],
        hits: list[dict[str, Any]],
        grouped: list[dict[str, Any]],
        canonical: CanonicalQuery,
    ) -> dict[str, Any]:
        total = ((raw.get("hits") or {}).get("total") or {}) if isinstance(raw, dict) else {}
        total_hits = total.get("value", 0) if isinstance(total, dict) else 0
        matched_topic_hits = sum(1 for hit in hits[:10] if hit.get("matched_terms"))
        specific_topics = self._specific_topics(canonical.primary_topics or canonical.topics)
        primary_specific_topic = specific_topics[0] if specific_topics else None
        matched_specific_topic_hits = sum(
            1 for hit in hits[:10] if any(term in (hit.get("matched_terms") or []) for term in specific_topics)
        )
        matched_primary_specific_topic_hits = sum(
            1 for hit in hits[:10] if primary_specific_topic and primary_specific_topic in (hit.get("matched_terms") or [])
        )
        reasons: list[str] = []
        status = "ok"
        if not hits or not grouped:
            status = "no_results"
            reasons.append("elasticsearch_returned_no_hits")
        elif primary_specific_topic and matched_primary_specific_topic_hits == 0:
            status = "low_confidence"
            reasons.append("top_hits_do_not_contain_primary_specific_topic")
        elif specific_topics and matched_specific_topic_hits == 0:
            status = "low_confidence"
            reasons.append("top_hits_do_not_contain_specific_parser_topics")
        return {
            "status": status,
            "reasons": reasons,
            "total_hits": total_hits,
            "returned_hits": len(hits),
            "grouped_items": len(grouped),
            "matched_topic_hits_in_top10": matched_topic_hits,
            "specific_topics": specific_topics,
            "matched_specific_topic_hits_in_top10": matched_specific_topic_hits,
            "primary_specific_topic": primary_specific_topic,
            "matched_primary_specific_topic_hits_in_top10": matched_primary_specific_topic_hits,
        }

    def _specific_topics(self, topics: list[str]) -> list[str]:
        result: list[str] = []
        for topic in topics:
            text = str(topic or "").strip()
            if not text or text in GENERIC_QUERY_TOPICS:
                continue
            if text not in result:
                result.append(text)
        return result


def _index_body(*, text_analyzer: str = "smartcn", embedding_dimension: int = 1024) -> dict[str, Any]:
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
        "tables_text",
        "canonical_terms",
        "surface_terms",
        "instruments",
        "entities",
        "time_horizon",
        "evidence_refs",
        "search_text",
    ]
    text_mapping = {"type": "text", "analyzer": text_analyzer, "search_analyzer": text_analyzer}
    properties: dict[str, Any] = {field: {"type": "keyword"} for field in keyword_fields}
    properties.update({field: dict(text_mapping) for field in text_fields})
    properties.update(
        {
            "source_url": {"type": "keyword", "index": False},
            "tables": {"type": "object", "enabled": False},
            "published_at": {"type": "date", "ignore_malformed": True},
            "published_at_ts": {"type": "long"},
            "card_index": {"type": "long"},
            "embedding": {
                "type": "dense_vector",
                "dims": embedding_dimension,
                "index": True,
                "similarity": "cosine",
            },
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
