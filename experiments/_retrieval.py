from __future__ import annotations

import json
import logging
import math
import shutil
import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Any

from _common import CorpusUnit, ParsedQuery, corpus_hit_from_unit, lexical_tokenize

logger = logging.getLogger("experiments.retrieval")


def optional_import_error(package_name: str, install_hint: str) -> RuntimeError:
    return RuntimeError(f"missing optional dependency: {package_name}. Install with: {install_hint}")


class DenseEncoder:
    def __init__(self, *, backend: str, model_name: str, device: str = "auto") -> None:
        self.backend = backend
        self.model_name = model_name
        self.device = device
        self._model: Any | None = None

    def _load(self) -> None:
        if self._model is not None:
            return
        if self.backend == "sentence_transformers":
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:  # pragma: no cover - runtime dependency
                raise optional_import_error("sentence-transformers", "pip install -r requirements-experiments.txt") from exc

            chosen_device = self.device
            if chosen_device == "auto":
                try:
                    import torch

                    chosen_device = "cuda" if torch.cuda.is_available() else "cpu"
                except ImportError:
                    chosen_device = "cpu"
            self._model = SentenceTransformer(self.model_name, device=chosen_device)
            return
        if self.backend == "fastembed":
            try:
                from fastembed import TextEmbedding
            except ImportError as exc:  # pragma: no cover - runtime dependency
                raise optional_import_error("fastembed", "pip install -r requirements-experiments.txt") from exc

            self._model = TextEmbedding(model_name=self.model_name)
            return
        raise ValueError(f"unsupported dense backend: {self.backend}")

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self._load()
        assert self._model is not None
        if self.backend == "sentence_transformers":
            vectors = self._model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            return [vector.tolist() for vector in vectors]
        vectors = list(self._model.embed(texts))
        return [vector.tolist() for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        self._load()
        assert self._model is not None
        if self.backend == "sentence_transformers":
            vector = self._model.encode([text], normalize_embeddings=True, show_progress_bar=False)[0]
            return vector.tolist()
        if hasattr(self._model, "query_embed"):
            return list(self._model.query_embed(text))[0].tolist()
        return list(self._model.embed([text]))[0].tolist()


class SparseEncoder:
    def __init__(self, *, model_name: str) -> None:
        self.model_name = model_name
        self._model: Any | None = None

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            from fastembed import SparseTextEmbedding
        except ImportError as exc:  # pragma: no cover - runtime dependency
            raise optional_import_error("fastembed", "pip install -r requirements-experiments.txt") from exc

        self._model = SparseTextEmbedding(model_name=self.model_name)

    def embed_documents(self, texts: list[str]) -> list[dict[str, list[float] | list[int]]]:
        self._load()
        assert self._model is not None
        vectors = list(self._model.embed(texts))
        return [
            {
                "indices": [int(index) for index in vector.indices.tolist()],
                "values": [float(value) for value in vector.values.tolist()],
            }
            for vector in vectors
        ]

    def embed_query(self, text: str) -> dict[str, list[float] | list[int]]:
        self._load()
        assert self._model is not None
        if hasattr(self._model, "query_embed"):
            vector = list(self._model.query_embed(text))[0]
        else:
            vector = list(self._model.embed([text]))[0]
        return {
            "indices": [int(index) for index in vector.indices.tolist()],
            "values": [float(value) for value in vector.values.tolist()],
        }


def prepare_qdrant_output_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def qdrant_client_local(path: Path):
    try:
        from qdrant_client import QdrantClient
    except ImportError as exc:  # pragma: no cover - runtime dependency
        raise optional_import_error("qdrant-client", "pip install -r requirements-experiments.txt") from exc

    return QdrantClient(path=str(path))


def create_dense_collection(client, *, collection_name: str, vector_size: int) -> None:
    from qdrant_client import models

    if client.collection_exists(collection_name):
        client.delete_collection(collection_name)
    client.create_collection(
        collection_name=collection_name,
        vectors_config={"dense": models.VectorParams(size=vector_size, distance=models.Distance.COSINE)},
    )


def create_sparse_collection(client, *, collection_name: str) -> None:
    from qdrant_client import models

    if client.collection_exists(collection_name):
        client.delete_collection(collection_name)
    client.create_collection(
        collection_name=collection_name,
        vectors_config={"stub": models.VectorParams(size=1, distance=models.Distance.COSINE)},
        sparse_vectors_config={"sparse": models.SparseVectorParams()},
    )


def create_hybrid_collection(client, *, collection_name: str, vector_size: int) -> None:
    from qdrant_client import models

    if client.collection_exists(collection_name):
        client.delete_collection(collection_name)
    client.create_collection(
        collection_name=collection_name,
        vectors_config={"dense": models.VectorParams(size=vector_size, distance=models.Distance.COSINE)},
        sparse_vectors_config={"sparse": models.SparseVectorParams()},
    )


def upsert_dense_units(client, *, collection_name: str, units: list[CorpusUnit], vectors: list[list[float]]) -> None:
    from qdrant_client import models

    points = [
        models.PointStruct(
            id=index,
            vector={"dense": vector},
            payload={**unit.to_payload(), "text": unit.text},
        )
        for index, (unit, vector) in enumerate(zip(units, vectors, strict=True), start=1)
    ]
    client.upsert(collection_name=collection_name, points=points, wait=True)


def upsert_sparse_units(client, *, collection_name: str, units: list[CorpusUnit], sparse_vectors: list[dict[str, list[float] | list[int]]]) -> None:
    from qdrant_client import models

    points = []
    for index, (unit, sparse) in enumerate(zip(units, sparse_vectors, strict=True), start=1):
        points.append(
            models.PointStruct(
                id=index,
                vector={
                    "stub": [0.0],
                    "sparse": models.SparseVector(indices=sparse["indices"], values=sparse["values"]),
                },
                payload={**unit.to_payload(), "text": unit.text},
            )
        )
    client.upsert(collection_name=collection_name, points=points, wait=True)


def upsert_hybrid_units(
    client,
    *,
    collection_name: str,
    units: list[CorpusUnit],
    dense_vectors: list[list[float]],
    sparse_vectors: list[dict[str, list[float] | list[int]]],
) -> None:
    from qdrant_client import models

    points = []
    for index, (unit, dense, sparse) in enumerate(zip(units, dense_vectors, sparse_vectors, strict=True), start=1):
        points.append(
            models.PointStruct(
                id=index,
                vector={
                    "dense": dense,
                    "sparse": models.SparseVector(indices=sparse["indices"], values=sparse["values"]),
                },
                payload={**unit.to_payload(), "text": unit.text},
            )
        )
    client.upsert(collection_name=collection_name, points=points, wait=True)


def build_qdrant_filter(filters: dict[str, Any] | None):
    if not filters:
        return None
    try:
        from qdrant_client import models
    except ImportError as exc:  # pragma: no cover - runtime dependency
        raise optional_import_error("qdrant-client", "pip install -r requirements-experiments.txt") from exc

    must = []
    creator = filters.get("creator")
    if creator:
        must.append(models.FieldCondition(key="creator", match=models.MatchValue(value=creator)))
    source_types = filters.get("source_types") or []
    if source_types:
        for source_type in source_types:
            must.append(models.FieldCondition(key="source_type", match=models.MatchValue(value=source_type)))
    gte = filters.get("published_at_gte_ts")
    lte = filters.get("published_at_lte_ts")
    if gte is not None or lte is not None:
        must.append(models.FieldCondition(key="published_at_ts", range=models.Range(gte=gte, lte=lte)))
    if not must:
        return None
    return models.Filter(must=must)


def normalize_query_filters(parsed: ParsedQuery) -> dict[str, Any]:
    normalized = dict(parsed.filters)
    if parsed.filters.get("published_at_gte"):
        from _common import to_unix_ts

        normalized["published_at_gte_ts"] = to_unix_ts(parsed.filters["published_at_gte"])
        normalized["published_at_lte_ts"] = to_unix_ts(parsed.filters["published_at_lte"])
    return normalized


def _unwrap_qdrant_hits(response: Any) -> list[Any]:
    if hasattr(response, "points"):
        return list(response.points)
    if isinstance(response, list):
        return response
    return list(getattr(response, "result", []))


def query_dense(client, *, collection_name: str, query_vector: list[float], limit: int, parsed: ParsedQuery | None = None) -> list[dict[str, Any]]:
    filters = build_qdrant_filter(normalize_query_filters(parsed) if parsed else None)
    response = client.query_points(
        collection_name=collection_name,
        query=query_vector,
        using="dense",
        limit=limit,
        with_payload=True,
        query_filter=filters,
    )
    hits = []
    for point in _unwrap_qdrant_hits(response):
        payload = dict(point.payload or {})
        payload["score"] = round(float(point.score), 6)
        hits.append(payload)
    return hits


def query_sparse(client, *, collection_name: str, sparse_query: dict[str, list[float] | list[int]], limit: int, parsed: ParsedQuery | None = None) -> list[dict[str, Any]]:
    from qdrant_client import models

    filters = build_qdrant_filter(normalize_query_filters(parsed) if parsed else None)
    response = client.query_points(
        collection_name=collection_name,
        query=models.SparseVector(indices=sparse_query["indices"], values=sparse_query["values"]),
        using="sparse",
        limit=limit,
        with_payload=True,
        query_filter=filters,
    )
    hits = []
    for point in _unwrap_qdrant_hits(response):
        payload = dict(point.payload or {})
        payload["score"] = round(float(point.score), 6)
        hits.append(payload)
    return hits


def query_hybrid_rrf_native(
    client,
    *,
    collection_name: str,
    dense_query: list[float],
    sparse_query: dict[str, list[float] | list[int]],
    limit: int,
    parsed: ParsedQuery | None = None,
    prefetch_limit: int | None = None,
) -> list[dict[str, Any]]:
    from qdrant_client import models

    filters = build_qdrant_filter(normalize_query_filters(parsed) if parsed else None)
    prefetch_limit = prefetch_limit or max(limit * 3, 15)
    response = client.query_points(
        collection_name=collection_name,
        prefetch=[
            models.Prefetch(query=dense_query, using="dense", limit=prefetch_limit),
            models.Prefetch(
                query=models.SparseVector(indices=sparse_query["indices"], values=sparse_query["values"]),
                using="sparse",
                limit=prefetch_limit,
            ),
        ],
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=limit,
        with_payload=True,
        query_filter=filters,
    )
    hits = []
    for point in _unwrap_qdrant_hits(response):
        payload = dict(point.payload or {})
        payload["score"] = round(float(point.score), 6)
        hits.append(payload)
    return hits


def rrf_fuse(result_sets: list[list[dict[str, Any]]], *, limit: int, k: int = 60) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for result_set in result_sets:
        for rank, hit in enumerate(result_set, start=1):
            unit_id = str(hit["unit_id"])
            bucket = merged.setdefault(unit_id, {**hit, "rrf_score": 0.0})
            bucket["rrf_score"] += 1.0 / (k + rank)
    ranked = sorted(merged.values(), key=lambda item: item["rrf_score"], reverse=True)
    for row in ranked:
        row["score"] = round(row.pop("rrf_score"), 6)
    return ranked[:limit]


def build_sqlite_fts_index(db_path: Path, units: list[CorpusUnit]) -> None:
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE docs (
            unit_id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL,
            creator TEXT NOT NULL,
            title TEXT NOT NULL,
            source_type TEXT NOT NULL,
            published_at TEXT NOT NULL,
            published_at_ts INTEGER NOT NULL,
            unit_type TEXT NOT NULL,
            text TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE docs_fts USING fts5(
            unit_id UNINDEXED,
            tokenized_text
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO docs (
            unit_id, item_id, creator, title, source_type, published_at, published_at_ts, unit_type, text
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                unit.unit_id,
                unit.item_id,
                unit.creator,
                unit.title,
                unit.source_type,
                unit.published_at,
                unit.published_at_ts,
                unit.unit_type,
                unit.text,
            )
            for unit in units
        ],
    )
    conn.executemany(
        "INSERT INTO docs_fts (unit_id, tokenized_text) VALUES (?, ?)",
        [(unit.unit_id, lexical_tokenize(unit.text)) for unit in units],
    )
    conn.commit()
    conn.close()


def query_sqlite_fts(db_path: Path, *, parsed: ParsedQuery, limit: int) -> list[dict[str, Any]]:
    tokenized_query = lexical_tokenize(parsed.search_text or parsed.raw_query)
    if not tokenized_query.strip():
        return []
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT docs.*, bm25(docs_fts) AS rank_score
        FROM docs_fts
        JOIN docs ON docs.unit_id = docs_fts.unit_id
        WHERE docs_fts MATCH ?
        ORDER BY rank_score ASC
        LIMIT ?
        """,
        (tokenized_query, limit * 5),
    ).fetchall()
    conn.close()

    filtered = []
    for row in rows:
        payload = dict(row)
        if not _matches_filters(payload, parsed.filters):
            continue
        payload["score"] = round(float(-payload.pop("rank_score")), 6)
        payload["text"] = payload["text"].replace("\n", " ")[:220]
        filtered.append(payload)
        if len(filtered) >= limit:
            break
    return filtered


def _matches_filters(payload: dict[str, Any], filters: dict[str, Any]) -> bool:
    creator = filters.get("creator")
    if creator and payload.get("creator") != creator:
        return False
    source_types = filters.get("source_types") or []
    if source_types and payload.get("source_type") not in source_types:
        return False
    gte = filters.get("published_at_gte")
    lte = filters.get("published_at_lte")
    if gte and payload.get("published_at") < gte:
        return False
    if lte and payload.get("published_at") > lte:
        return False
    return True
