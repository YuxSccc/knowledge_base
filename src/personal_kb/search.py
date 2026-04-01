from __future__ import annotations

import json
import logging
import re
import shutil
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

from .config import AppPaths, Settings
from .db import Database
from .note_adapter import build_note_units
from .query_parser import DEFAULT_FALLBACK_UNIT_TYPES, SearchRequest
from .storage import item_paths, stable_id
from .utils import format_hms, utc_now_iso

logger = logging.getLogger(__name__)

KIND_TO_UNIT_TYPES = {
    "viewpoint": ["thesis"],
    "theory": ["knowledge_point", "method"],
    "prediction": ["prediction"],
    "action": ["prediction"],
    "watch": ["watch_item"],
    "risk": ["risk"],
    "fact": ["key_fact"],
    "overview": ["item_overview"],
}

DEFAULT_PRIMARY_UNIT_TYPES = [
    "item_overview",
    "thesis",
    "knowledge_point",
    "method",
    "prediction",
    "watch_item",
    "risk",
    "key_fact",
]


def _parse_iso_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _to_unix_ts(value: str) -> int:
    return int(_parse_iso_datetime(value).timestamp())


def lexical_terms(text: str) -> list[str]:
    normalized = text.lower()
    ascii_terms = re.findall(r"[a-z0-9_]+", normalized)
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{1,}", text)
    tokens: list[str] = []
    seen: set[str] = set()
    for term in ascii_terms:
        if term not in seen:
            tokens.append(term)
            seen.add(term)
    for run in cjk_runs:
        candidates: list[str] = []
        if len(run) <= 4:
            candidates.append(run)
        if len(run) == 1:
            candidates.append(run)
        else:
            for idx in range(len(run) - 1):
                candidates.append(run[idx : idx + 2])
        for term in candidates:
            if term not in seen:
                tokens.append(term)
                seen.add(term)
    return tokens


def lexical_tokenize(text: str) -> str:
    return " ".join(lexical_terms(text))


def qdrant_point_id(unit_id: str) -> int:
    return int(hashlib.sha256(unit_id.encode("utf-8")).hexdigest()[:15], 16)


@dataclass
class RetrievalHit:
    unit_id: str
    item_id: str
    unit_type: str
    source_stage: str
    creator: str
    title: str
    source_type: str
    source_url: str
    published_at: str
    text: str
    metadata_json: dict[str, Any]
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "item_id": self.item_id,
            "unit_type": self.unit_type,
            "source_stage": self.source_stage,
            "creator": self.creator,
            "title": self.title,
            "source_type": self.source_type,
            "source_url": self.source_url,
            "published_at": self.published_at,
            "text": self.text,
            "metadata": self.metadata_json,
            "score": round(float(self.score), 6),
        }


class DenseEncoder:
    def __init__(self, *, model_name: str, device: str, query_prefix: str, document_prefix: str) -> None:
        self.model_name = model_name
        self.device = device
        self.query_prefix = query_prefix
        self.document_prefix = document_prefix
        self._model: SentenceTransformer | None = None

    def _load(self) -> SentenceTransformer:
        if self._model is None:
            chosen_device = self.device
            if chosen_device == "auto":
                try:
                    import torch

                    chosen_device = "cuda" if torch.cuda.is_available() else "cpu"
                except ImportError:
                    chosen_device = "cpu"
            self._model = SentenceTransformer(self.model_name, device=chosen_device)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        model = self._load()
        payload = [f"{self.document_prefix}{text}" if self.document_prefix else text for text in texts]
        vectors = model.encode(payload, normalize_embeddings=True, show_progress_bar=False)
        return [vector.tolist() for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        model = self._load()
        payload = f"{self.query_prefix}{text}" if self.query_prefix else text
        vector = model.encode([payload], normalize_embeddings=True, show_progress_bar=False)[0]
        return vector.tolist()


class SearchService:
    def __init__(self, *, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.paths = paths
        self.settings = settings
        self.db = db
        self.encoder = DenseEncoder(
            model_name=settings.embedding_model,
            device=settings.embedding_device,
            query_prefix=settings.embedding_query_instruction,
            document_prefix=settings.embedding_document_instruction,
        )

    def index_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            note = self.db.get_normalized_note(item_id)
            fallback_stage = self._fallback_stage(item)
            desired_stages = {fallback_stage}
            if note and note.get("status") == "succeeded":
                desired_stages.add("normalized")
            existing_stages = self.db.get_retrieval_unit_stages(item_id)
            if desired_stages.issubset(existing_stages) and self._qdrant_has_item_stage_points(
                item_id=item_id,
                source_stages=desired_stages,
            ):
                results.append({"item_id": item_id, "status": "skipped", "reason": "already_indexed"})
                continue

            generated_at = utc_now_iso()
            units: list[dict[str, Any]] = []
            if note and note.get("status") == "succeeded":
                units.extend(build_note_units(note["note_json"], item=item, created_at=generated_at))
            units.extend(self._build_fallback_units(item, created_at=generated_at))
            prepared_units = [self._prepare_unit(unit) for unit in units if unit.get("text")]
            self.db.replace_retrieval_units(item_id, prepared_units)
            if prepared_units:
                self._upsert_qdrant_units(prepared_units)
            results.append(
                {
                    "item_id": item_id,
                    "status": "indexed",
                    "unit_count": len(prepared_units),
                    "stages": sorted(desired_stages),
                }
            )
        return results

    def delete_index(self, *, item_ids: list[str] | None = None) -> dict[str, Any]:
        if item_ids is None:
            self.db.clear_retrieval_units()
            client = self._qdrant_client()
            if client.collection_exists(self.settings.qdrant_collection):
                client.delete_collection(self.settings.qdrant_collection)
            shutil.rmtree(self.paths.qdrant_dir, ignore_errors=True)
            self.paths.qdrant_dir.mkdir(parents=True, exist_ok=True)
            return {"status": "deleted", "scope": "all"}

        unit_ids = self.db.delete_retrieval_units(item_ids=item_ids)
        self._delete_qdrant_points(unit_ids)
        return {"status": "deleted", "scope": "items", "item_ids": item_ids, "unit_count": len(unit_ids)}

    def delete_index_stage(self, *, item_ids: list[str], source_stage: str) -> dict[str, Any]:
        unit_ids = self.db.delete_retrieval_units(item_ids=item_ids, source_stage=source_stage)
        self._delete_qdrant_points(unit_ids)
        return {
            "status": "deleted",
            "scope": "items",
            "source_stage": source_stage,
            "item_ids": item_ids,
            "unit_count": len(unit_ids),
        }

    def search(self, request: SearchRequest, *, base_now: datetime) -> dict[str, Any]:
        applied = request.with_default_time_window(base_now=base_now, months=self.settings.default_search_months)
        primary_unit_types = self._primary_unit_types(applied.kinds)
        query_text = applied.search_text.strip() or " ".join(applied.keywords).strip()

        results = self._search_units(
            request=applied,
            query_text=query_text,
            unit_types=primary_unit_types,
            limit=applied.limit,
        )
        if len(results) < applied.limit:
            fallback_results = self._search_units(
                request=applied,
                query_text=query_text,
                unit_types=DEFAULT_FALLBACK_UNIT_TYPES,
                limit=applied.limit - len(results),
                exclude_unit_ids={row.unit_id for row in results},
            )
            results.extend(fallback_results)
        return {
            "search": applied.to_dict(),
            "results": [row.to_dict() for row in results[: applied.limit]],
        }

    def _search_units(
        self,
        *,
        request: SearchRequest,
        query_text: str,
        unit_types: list[str],
        limit: int,
        exclude_unit_ids: set[str] | None = None,
    ) -> list[RetrievalHit]:
        exclude_unit_ids = exclude_unit_ids or set()
        if limit <= 0:
            return []
        if not query_text:
            rows = self.db.query_retrieval_units_filtered(
                creator=request.creator,
                source_types=request.source_types,
                unit_types=unit_types,
                published_at_gte=request.published_at_gte,
                published_at_lte=request.published_at_lte,
                limit=limit * 3,
            )
            hits = [self._hit_from_row(row, score=1.0) for row in rows if row["unit_id"] not in exclude_unit_ids]
            return hits[:limit]

        dense_hits = self._query_dense(
            query_text=query_text,
            request=request,
            unit_types=unit_types,
            limit=max(limit * 5, 20),
        )
        lexical_query = lexical_tokenize(query_text)
        lexical_hits = self.db.query_retrieval_units_fts(
            tokenized_query=lexical_query,
            creator=request.creator,
            source_types=request.source_types,
            unit_types=unit_types,
            published_at_gte=request.published_at_gte,
            published_at_lte=request.published_at_lte,
            limit=max(limit * 5, 20),
        )
        fused = self._rrf_fuse(
            [
                [self._hit_from_row(row, score=float(row["score"])) for row in dense_hits],
                [self._hit_from_row(row, score=float(row["score"])) for row in lexical_hits],
            ],
            limit=max(limit * 3, 20),
            requested_unit_types=unit_types,
        )
        return [row for row in fused if row.unit_id not in exclude_unit_ids][:limit]

    def _query_dense(
        self,
        *,
        query_text: str,
        request: SearchRequest,
        unit_types: list[str],
        limit: int,
    ) -> list[dict[str, Any]]:
        client = self._try_qdrant_client()
        if client is None:
            return []
        if not self._qdrant_collection_has_points(client):
            return []
        vector = self.encoder.embed_query(query_text)
        query_filter = self._build_qdrant_filter(request=request, unit_types=unit_types)
        response = client.query_points(
            collection_name=self.settings.qdrant_collection,
            query=vector,
            using="dense",
            limit=limit,
            with_payload=True,
            query_filter=query_filter,
        )
        hits: list[dict[str, Any]] = []
        for point in self._unwrap_qdrant_hits(response):
            payload = dict(point.payload or {})
            payload["score"] = round(float(point.score), 6)
            metadata = payload.get("metadata_json")
            if isinstance(metadata, str):
                try:
                    import json

                    payload["metadata_json"] = json.loads(metadata)
                except json.JSONDecodeError:
                    payload["metadata_json"] = {}
            hits.append(payload)
        return hits

    def _unwrap_qdrant_hits(self, response: Any) -> list[Any]:
        if hasattr(response, "points"):
            return list(response.points)
        if isinstance(response, list):
            return response
        return list(getattr(response, "result", []))

    def _rrf_fuse(
        self,
        result_sets: list[list[RetrievalHit]],
        *,
        limit: int,
        requested_unit_types: list[str],
        k: int = 60,
    ) -> list[RetrievalHit]:
        merged: dict[str, RetrievalHit] = {}
        scores: dict[str, float] = {}
        for result_set in result_sets:
            for rank, hit in enumerate(result_set, start=1):
                merged.setdefault(hit.unit_id, hit)
                scores[hit.unit_id] = scores.get(hit.unit_id, 0.0) + 1.0 / (k + rank)
        ranked = list(merged.values())
        priorities = {unit_type: index for index, unit_type in enumerate(requested_unit_types)}
        ranked.sort(
            key=lambda hit: (
                priorities.get(hit.unit_type, len(priorities)),
                -scores.get(hit.unit_id, 0.0),
                -_to_unix_ts(hit.published_at),
            )
        )
        return [
            RetrievalHit(
                unit_id=hit.unit_id,
                item_id=hit.item_id,
                unit_type=hit.unit_type,
                source_stage=hit.source_stage,
                creator=hit.creator,
                title=hit.title,
                source_type=hit.source_type,
                source_url=hit.source_url,
                published_at=hit.published_at,
                text=hit.text,
                metadata_json=hit.metadata_json,
                score=scores.get(hit.unit_id, 0.0),
            )
            for hit in ranked[:limit]
        ]

    def _primary_unit_types(self, kinds: list[str]) -> list[str]:
        if not kinds:
            return list(DEFAULT_PRIMARY_UNIT_TYPES)
        unit_types: list[str] = []
        for kind in kinds:
            for unit_type in KIND_TO_UNIT_TYPES.get(kind, []):
                if unit_type not in unit_types:
                    unit_types.append(unit_type)
        return unit_types or list(DEFAULT_PRIMARY_UNIT_TYPES)

    def _prepare_unit(self, unit: dict[str, Any]) -> dict[str, Any]:
        payload = dict(unit)
        payload["published_at_ts"] = _to_unix_ts(payload["published_at"])
        payload["tokenized_text"] = lexical_tokenize(str(payload["text"]))
        return payload

    def _build_transcript_units(
        self,
        item: dict[str, Any],
        *,
        created_at: str,
        chunk_target_chars: int = 700,
        chunk_overlap_chars: int = 140,
    ) -> list[dict[str, Any]]:
        segments = self.db.load_transcript_segments(str(item["item_id"]))
        if not segments:
            return []
        creator = str(item.get("creator_name") or "")
        published_at = str(item.get("source_published_at") or "")
        units: list[dict[str, Any]] = []
        current: list[dict[str, Any]] = []
        current_chars = 0
        chunk_index = 0
        for segment in segments:
            current.append(segment)
            current_chars += len(segment["text"])
            if current_chars >= chunk_target_chars:
                units.append(self._make_chunk_unit(item, creator, published_at, current, chunk_index, created_at))
                chunk_index += 1
                current = self._carry_overlap(current, chunk_overlap_chars)
                current_chars = sum(len(seg["text"]) for seg in current)
        if current:
            units.append(self._make_chunk_unit(item, creator, published_at, current, chunk_index, created_at))
        return units

    def _build_fallback_units(self, item: dict[str, Any], *, created_at: str) -> list[dict[str, Any]]:
        if str(item.get("source_type")) in {"bilibili_video", "xiaohongshu_live_replay", "tencent_meeting_recording"}:
            return self._build_transcript_units(item, created_at=created_at)
        return self._build_document_units(item, created_at=created_at)

    def _build_document_units(
        self,
        item: dict[str, Any],
        *,
        created_at: str,
        chunk_target_chars: int = 1200,
    ) -> list[dict[str, Any]]:
        payload_path = item_paths(self.paths, str(item["item_id"])).extracted_dir / "source_text.json"
        if not payload_path.exists():
            return []
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        blocks = payload.get("blocks") or []
        if not blocks:
            return []
        creator = str(item.get("creator_name") or "")
        published_at = str(item.get("source_published_at") or "")
        units: list[dict[str, Any]] = []
        current_blocks: list[dict[str, Any]] = []
        current_chars = 0
        chunk_index = 0
        for block in blocks:
            text = str(block.get("text") or "").strip()
            if not text:
                continue
            current_blocks.append(block)
            current_chars += len(text)
            if current_chars >= chunk_target_chars:
                units.append(self._make_document_unit(item, creator, published_at, current_blocks, chunk_index, created_at))
                chunk_index += 1
                current_blocks = []
                current_chars = 0
        if current_blocks:
            units.append(self._make_document_unit(item, creator, published_at, current_blocks, chunk_index, created_at))
        return units

    def _carry_overlap(self, segments: list[dict[str, Any]], overlap_chars: int) -> list[dict[str, Any]]:
        if overlap_chars <= 0 or not segments:
            return []
        kept: list[dict[str, Any]] = []
        count = 0
        for segment in reversed(segments):
            kept.append(segment)
            count += len(segment["text"])
            if count >= overlap_chars:
                break
        kept.reverse()
        return kept

    def _make_chunk_unit(
        self,
        item: dict[str, Any],
        creator: str,
        published_at: str,
        segments: list[dict[str, Any]],
        chunk_index: int,
        created_at: str,
    ) -> dict[str, Any]:
        start_ms = int(segments[0]["start_ms"])
        end_ms = int(segments[-1]["end_ms"])
        body = "\n".join(segment["text"].strip() for segment in segments if segment["text"].strip())
        text = (
            f"标题: {item['title']}\n"
            f"作者: {creator}\n"
            f"发布时间: {published_at}\n"
            f"片段时间: {format_hms(start_ms / 1000)} - {format_hms(end_ms / 1000)}\n"
            f"正文:\n{body}"
        )
        return {
            "unit_id": stable_id("unit", f"{item['item_id']}:chunk:{chunk_index:03d}", length=24),
            "item_id": str(item["item_id"]),
            "source_stage": "transcript_fallback",
            "unit_type": "transcript_chunk",
            "creator": creator,
            "title": str(item["title"]),
            "source_type": str(item["source_type"]),
            "source_url": str(item["source_url"]),
            "published_at": published_at,
            "text": text,
            "metadata_json": {
                "content_modes": [],
                "domains": [],
                "instruments": [],
                "entities": [],
                "time_sensitivity": "unknown",
                "quality_flags": [],
                "time_horizon": "",
                "keywords": [],
                "evidence_refs": [
                    {
                        "start": format_hms(start_ms / 1000),
                        "end": format_hms(end_ms / 1000),
                    }
                ],
            },
            "created_at": created_at,
            "updated_at": created_at,
        }

    def _make_document_unit(
        self,
        item: dict[str, Any],
        creator: str,
        published_at: str,
        blocks: list[dict[str, Any]],
        chunk_index: int,
        created_at: str,
    ) -> dict[str, Any]:
        labels = [str(block.get("label") or f"Block {index + 1}") for index, block in enumerate(blocks)]
        body_parts = [f"[{label}]\n{str(block.get('text') or '').strip()}" for label, block in zip(labels, blocks)]
        text = (
            f"标题: {item['title']}\n"
            f"作者: {creator}\n"
            f"发布时间: {published_at}\n"
            f"来源: {item['source_type']}\n"
            f"正文:\n" + "\n\n".join(body_parts)
        )
        return {
            "unit_id": stable_id("unit", f"{item['item_id']}:doc:{chunk_index:03d}", length=24),
            "item_id": str(item["item_id"]),
            "source_stage": "text_fallback",
            "unit_type": "document_chunk",
            "creator": creator,
            "title": str(item["title"]),
            "source_type": str(item["source_type"]),
            "source_url": str(item["source_url"]),
            "published_at": published_at,
            "text": text,
            "metadata_json": {
                "content_modes": [],
                "domains": [],
                "instruments": [],
                "entities": [],
                "time_sensitivity": "unknown",
                "quality_flags": [],
                "time_horizon": "",
                "keywords": [],
                "evidence_refs": [{"label": label} for label in labels],
            },
            "created_at": created_at,
            "updated_at": created_at,
        }

    def _fallback_stage(self, item: dict[str, Any]) -> str:
        if str(item.get("source_type")) in {"bilibili_video", "xiaohongshu_live_replay", "tencent_meeting_recording"}:
            return "transcript_fallback"
        return "text_fallback"

    def _qdrant_client(self) -> QdrantClient:
        self.paths.qdrant_dir.mkdir(parents=True, exist_ok=True)
        return QdrantClient(path=str(self.paths.qdrant_dir))

    def _try_qdrant_client(self) -> QdrantClient | None:
        try:
            return self._qdrant_client()
        except RuntimeError as exc:
            logger.warning("Qdrant local unavailable; falling back to lexical retrieval only: %s", exc)
            return None

    def _qdrant_collection_exists(self) -> bool:
        client = self._try_qdrant_client()
        if client is None:
            return False
        return client.collection_exists(self.settings.qdrant_collection)

    def _qdrant_collection_has_points(self, client: QdrantClient) -> bool:
        if not client.collection_exists(self.settings.qdrant_collection):
            return False
        try:
            info = client.get_collection(self.settings.qdrant_collection)
        except Exception as exc:
            logger.warning("Unable to inspect Qdrant collection; skipping dense retrieval: %s", exc)
            return False
        points_count = getattr(info, "points_count", None)
        if isinstance(points_count, int):
            return points_count > 0
        return True

    def _qdrant_has_item_stage_points(self, *, item_id: str, source_stages: set[str]) -> bool:
        client = self._try_qdrant_client()
        if client is None:
            return False
        if not self._qdrant_collection_has_points(client):
            return False
        for source_stage in source_stages:
            query_filter = models.Filter(
                must=[
                    models.FieldCondition(key="item_id", match=models.MatchValue(value=item_id)),
                    models.FieldCondition(key="source_stage", match=models.MatchValue(value=source_stage)),
                ]
            )
            try:
                points, _ = client.scroll(
                    collection_name=self.settings.qdrant_collection,
                    scroll_filter=query_filter,
                    with_payload=False,
                    with_vectors=False,
                    limit=1,
                )
            except Exception as exc:
                logger.warning("Unable to inspect Qdrant points for %s/%s: %s", item_id, source_stage, exc)
                return False
            if not points:
                return False
        return True

    def _ensure_qdrant_collection(self, vector_size: int) -> None:
        client = self._qdrant_client()
        if client.collection_exists(self.settings.qdrant_collection):
            return
        client.create_collection(
            collection_name=self.settings.qdrant_collection,
            vectors_config={"dense": models.VectorParams(size=vector_size, distance=models.Distance.COSINE)},
        )

    def _upsert_qdrant_units(self, units: list[dict[str, Any]]) -> None:
        if not units:
            return
        vectors = self.encoder.embed_documents([str(unit["text"]) for unit in units])
        self._ensure_qdrant_collection(len(vectors[0]))
        client = self._qdrant_client()
        points = []
        for unit, vector in zip(units, vectors, strict=True):
            points.append(
                models.PointStruct(
                    id=qdrant_point_id(str(unit["unit_id"])),
                    vector={"dense": vector},
                    payload={
                        "unit_id": str(unit["unit_id"]),
                        "item_id": str(unit["item_id"]),
                        "source_stage": str(unit["source_stage"]),
                        "unit_type": str(unit["unit_type"]),
                        "creator": str(unit["creator"]),
                        "title": str(unit["title"]),
                        "source_type": str(unit["source_type"]),
                        "source_url": str(unit["source_url"]),
                        "published_at": str(unit["published_at"]),
                        "published_at_ts": int(unit["published_at_ts"]),
                        "text": str(unit["text"]),
                        "metadata_json": unit["metadata_json"],
                    },
                )
            )
        client.upsert(collection_name=self.settings.qdrant_collection, points=points, wait=True)

    def _delete_qdrant_points(self, unit_ids: list[str]) -> None:
        if not unit_ids:
            return
        client = self._qdrant_client()
        if not client.collection_exists(self.settings.qdrant_collection):
            return
        client.delete(
            collection_name=self.settings.qdrant_collection,
            points_selector=models.PointIdsList(points=[qdrant_point_id(str(unit_id)) for unit_id in unit_ids]),
            wait=True,
        )

    def _build_qdrant_filter(self, *, request: SearchRequest, unit_types: list[str]) -> models.Filter | None:
        must: list[models.Condition] = []
        if request.creator:
            must.append(models.FieldCondition(key="creator", match=models.MatchValue(value=request.creator)))
        if request.source_types:
            must.append(models.FieldCondition(key="source_type", match=models.MatchAny(any=request.source_types)))
        if unit_types:
            must.append(models.FieldCondition(key="unit_type", match=models.MatchAny(any=unit_types)))
        if request.published_at_gte or request.published_at_lte:
            must.append(
                models.FieldCondition(
                    key="published_at_ts",
                    range=models.Range(
                        gte=_to_unix_ts(request.published_at_gte) if request.published_at_gte else None,
                        lte=_to_unix_ts(request.published_at_lte) if request.published_at_lte else None,
                    ),
                )
            )
        if not must:
            return None
        return models.Filter(must=must)

    def _hit_from_row(self, row: dict[str, Any], *, score: float) -> RetrievalHit:
        metadata = row.get("metadata_json")
        if not isinstance(metadata, dict):
            metadata = {}
        return RetrievalHit(
            unit_id=str(row["unit_id"]),
            item_id=str(row["item_id"]),
            unit_type=str(row["unit_type"]),
            source_stage=str(row.get("source_stage") or ""),
            creator=str(row["creator"]),
            title=str(row["title"]),
            source_type=str(row["source_type"]),
            source_url=str(row["source_url"]),
            published_at=str(row["published_at"]),
            text=str(row["text"]),
            metadata_json=metadata,
            score=score,
        )
