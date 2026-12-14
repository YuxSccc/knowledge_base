"""One-time, read-only Elasticsearch import. Normal KB operations never contact ES."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import httpx

from ..config import AppPaths, Settings
from ..db import Database
from .documents import TopicCardDocument
from .embedding_identity import EmbeddingSpace
from .indexing import IndexService
from .local_index import LocalIndex


def _source_documents(
    api: httpx.Client,
    index: str,
    space: EmbeddingSpace,
    documents: list[TopicCardDocument],
) -> Iterator[TopicCardDocument]:
    def source_generation() -> str:
        info = api.get("").raise_for_status().json()[index]
        generation = info["settings"]["index"]["uuid"]
        if not generation or info["mappings"].get("_meta", {}).get("embedding_space") != space.metadata():
            raise RuntimeError("The Elasticsearch embedding space does not match the current settings")
        return generation

    generation = source_generation()
    counts = api.get("_count").raise_for_status().json()
    if counts.get("_shards", {}).get("failed") or counts["count"] != len(documents):
        raise RuntimeError("Source card count differs from current normalized notes")
    for offset in range(0, len(documents), 200):
        batch = documents[offset : offset + 200]
        response = api.post("_mget", json={"ids": [d.id for d in batch]}).raise_for_status()
        for doc, hit in zip(batch, response.json()["docs"], strict=True):
            source = hit.get("_source") or {}
            vector = source.pop("embedding", None)
            space_id = source.pop("embedding_space_id", None)
            if not hit.get("found") or hit.get("_id") != doc.id or source != doc.payload or space_id != space.id:
                raise RuntimeError(f"Missing, changed or incompatible source card {doc.id}")
            yield replace(doc, payload={**doc.payload, "embedding": vector, "embedding_space_id": space_id})
    if generation != source_generation():
        raise RuntimeError("Source index was replaced during migration")


def migrate_search(
    *,
    paths: AppPaths,
    settings: Settings,
    db: Database,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, int]:
    service = IndexService(paths=paths, settings=settings, db=db)
    destination = LocalIndex(paths=paths, settings=settings).path
    with service.index_lock(), TemporaryDirectory(dir=paths.data_dir, prefix=".search-import-") as folder:
        if destination.exists():
            raise FileExistsError(f"Refusing to overwrite {destination}")
        version = db.conn.execute("PRAGMA data_version").fetchone()[0]
        statuses = {s["item_id"]: s for s in db.list_item_index_statuses() if s["status"] == "succeeded"}
        documents = []
        imported = []
        for item in db.list_items():
            item_id = item["item_id"]
            cards = service.builder.build(item)
            status = statuses.get(item_id)
            if not cards and not status:
                continue
            if (
                not cards
                or not status
                or status["backend"] != "elasticsearch"
                or status["document_count"] != len(cards)
                or status["note_updated_at"] != db.get_normalized_note(item_id)["updated_at"]
            ):
                raise RuntimeError(f"Index status does not match normalized note {item_id}")
            documents.extend(cards)
            imported.append(item_id)

        values = {**os.environ, **{s["key"]: s["value"] for s in db.list_app_settings()}}
        url = values.get("KB_ES_URL", "http://127.0.0.1:9200").rstrip("/")
        name = values.get("KB_ES_INDEX", "personal_kb_topic_cards")
        key = values.get("KB_ES_API_KEY", "")
        user, password = values.get("KB_ES_USERNAME", ""), values.get("KB_ES_PASSWORD", "")
        staged = LocalIndex(paths=replace(paths, data_dir=Path(folder)), settings=settings)
        staged.ensure_index()
        with httpx.Client(
            base_url=f"{url}/{quote(name, safe='')}/",
            timeout=float(values.get("KB_ES_TIMEOUT_SECONDS", 30)),
            headers={"Authorization": f"ApiKey {key}"} if key else {},
            auth=(user, password) if not key and (user or password) else None,
            trust_env=False,
            transport=transport,
        ) as api:
            count = staged.load_empty(_source_documents(api, name, service.embedding_space, documents))

        # The staging writer has closed, so all committed pages must be in the main file.
        if Path(f"{staged.path}-wal").exists():
            raise RuntimeError("Staging WAL has not been checkpointed")
        staged.path.chmod(0o600)
        with db.conn:
            db.conn.execute("BEGIN IMMEDIATE")
            if version != db.conn.execute("PRAGMA data_version").fetchone()[0]:
                raise RuntimeError("KB metadata changed during migration. Retry with other writers stopped.")
            db.conn.executemany(
                "INSERT INTO item_index_cleanup(target,item_id,generation,pending) VALUES (?,?,0,0)",
                ((service.cleanup_target, item_id) for item_id in imported),
            )
            db.conn.executemany(
                "UPDATE item_index_status SET backend='sqlite' WHERE item_id=?", ((i,) for i in imported)
            )
            # A link in the same directory tree is atomic and cannot overwrite an existing index.
            os.link(staged.path, destination)
    return {"items": len(imported), "cards": count}
