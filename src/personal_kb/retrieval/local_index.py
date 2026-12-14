"""Transactional, independently rebuildable search index for one KB data directory."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from typing import Any
from uuid import uuid4

import numpy as np

from ..config import AppPaths, Settings
from .documents import TopicCardDocument
from .embedding_identity import EMBEDDING_SPACE_FIELD, EmbeddingSpace
from .tokenizer import card_terms

_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_metadata (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    generation TEXT NOT NULL, space_id TEXT NOT NULL, space_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY, doc_id TEXT UNIQUE NOT NULL, item_id TEXT NOT NULL,
    creator TEXT NOT NULL, organizations TEXT NOT NULL, series_ids TEXT NOT NULL,
    source_type TEXT NOT NULL, published_at_ts INTEGER NOT NULL, types TEXT NOT NULL,
    payload TEXT NOT NULL
);
-- Keep metadata scans off the payload and embedding pages.
CREATE INDEX IF NOT EXISTS card_filters ON cards
    (item_id, creator, organizations, series_ids, source_type, published_at_ts, types);
CREATE TABLE IF NOT EXISTS vectors (
    card_id INTEGER PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE, embedding BLOB NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS card_fts USING fts5(headtext, abstracttext, extra);
CREATE TRIGGER IF NOT EXISTS delete_terms AFTER DELETE ON cards BEGIN
    DELETE FROM card_fts WHERE rowid = OLD.id;
END;
"""


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class LocalIndex:
    def __init__(self, *, paths: AppPaths, settings: Settings) -> None:
        self.path = paths.data_dir / "search.sqlite"
        self.settings = settings
        self.embedding_space = EmbeddingSpace.from_settings(settings)

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        """Keep metadata, match lists, vectors and card payloads on the same snapshot."""
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            yield conn

    @contextmanager
    def _writer(self, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON")
            if create:
                # A 1024-dimensional float32 vector already fills a 4KiB page.
                conn.execute("PRAGMA page_size = 16384")
                conn.execute("PRAGMA journal_mode = WAL")
                conn.executescript(_SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def current_generation(self, conn: sqlite3.Connection) -> str | None:
        row = conn.execute("SELECT generation, space_id FROM index_metadata").fetchone()
        return row[0] if row and row[1] == self.embedding_space.id else None

    def get_current_index_uuid(self) -> str | None:
        if not self.path.is_file():
            return None
        with self.reader() as conn:
            return self.current_generation(conn)

    def check_connection(self) -> dict[str, Any]:
        try:
            with self.reader() as conn:
                conn.execute("SELECT rowid FROM card_fts LIMIT 1")
                return {"ok": True, "backend": "sqlite", "vectors": bool(self.current_generation(conn))}
        except sqlite3.Error as exc:
            return {"ok": False, "backend": "sqlite", "error_text": str(exc)}

    def ensure_index(self) -> None:
        self._initialize(recreate=False)

    def recreate_index(self) -> None:
        self._initialize(recreate=True)

    def _initialize(self, *, recreate: bool) -> None:
        with self._writer(create=True) as conn:
            if recreate:
                conn.execute("DELETE FROM cards")
                conn.execute("DELETE FROM index_metadata")
            elif conn.execute("SELECT 1 FROM index_metadata").fetchone():
                if not self.current_generation(conn):
                    raise RuntimeError("Embedding space changed. Run ./kb index --recreate to rebuild the local index.")
                return
            conn.execute(
                "INSERT INTO index_metadata VALUES (1, ?, ?, ?)",
                (uuid4().hex, self.embedding_space.id, _json(self.embedding_space.metadata())),
            )

    def delete_index(self, *, ignore_missing: bool = False) -> None:
        if ignore_missing and not self.path.exists():
            return
        # Never unlink a database that another process might have open.
        with self._writer() as conn:
            conn.execute("DELETE FROM cards")
            conn.execute("DELETE FROM index_metadata")

    def delete_items(self, item_ids: list[str]) -> dict[str, int]:
        if not item_ids or not self.path.exists():
            return {"deleted": 0}
        with self._writer() as conn:
            cursor = conn.executemany("DELETE FROM cards WHERE item_id = ?", ((k,) for k in item_ids))
            return {"deleted": cursor.rowcount}

    def item_is_current(self, documents: Sequence[TopicCardDocument]) -> bool:
        if not documents or not self.path.exists():
            return False
        with self.reader() as conn:
            if not self.current_generation(conn):
                return False
            rows = conn.execute(
                """SELECT doc_id, payload, length(embedding) FROM cards
                   LEFT JOIN vectors ON card_id = cards.id WHERE item_id = ?""",
                (documents[0].item_id,),
            )
            stored = {key: (json.loads(payload), size) for key, payload, size in rows}
        if len(stored) != len(documents):
            return False
        for document in documents:
            payload, size = stored.get(document.id, ({}, None))
            if (
                size != 4 * self.embedding_space.dimension
                or payload.pop(EMBEDDING_SPACE_FIELD, None) != self.embedding_space.id
            ):
                return False
            if payload != document.payload:
                return False
        return True

    def load_empty(self, documents: Iterable[TopicCardDocument]) -> int:
        """Bulk load an unpublished database, checking the FTS and vector rows before handoff."""
        count = 0
        with self._writer() as conn:
            if not self.current_generation(conn) or conn.execute("SELECT 1 FROM cards LIMIT 1").fetchone():
                raise RuntimeError("Bulk import requires an empty index with a matching embedding space")
            for document in documents:
                self._insert(conn, document)
                count += 1
            conn.execute("INSERT INTO card_fts(card_fts) VALUES ('optimize')")
            conn.execute("INSERT INTO card_fts(card_fts) VALUES ('integrity-check')")
            joined = conn.execute(
                "SELECT count(*) FROM cards c JOIN vectors v ON c.id=v.card_id JOIN card_fts f ON f.rowid=c.id"
            ).fetchone()[0]
            if not count or joined != count or conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Search index validation failed")
        return count

    def replace_item(self, documents: Sequence[TopicCardDocument]) -> int:
        """Publish a complete item, including new vectors and FTS terms, in one transaction."""
        if not documents:
            raise ValueError("A replacement must contain at least one card")
        item_id = documents[0].item_id
        with self._writer() as conn:
            if not self.current_generation(conn):
                raise RuntimeError("Index embedding space changed before write")
            old = {r[0] for r in conn.execute("SELECT doc_id FROM cards WHERE item_id = ?", (item_id,))}
            conn.execute("DELETE FROM cards WHERE item_id = ?", (item_id,))
            for doc in documents:
                if doc.item_id != item_id or doc.payload.get("item_id") != item_id:
                    raise ValueError("Cannot replace cards belonging to multiple items")
                self._insert(conn, doc)
                old.discard(doc.id)
        return len(old)

    def _insert(self, conn: sqlite3.Connection, doc: TopicCardDocument) -> None:
        payload = doc.payload.copy()
        if payload.get(EMBEDDING_SPACE_FIELD) != self.embedding_space.id:
            raise ValueError("Unexpected embedding space")
        vector = np.asarray(payload.pop("embedding", None), dtype="<f4")
        if vector.shape != (self.embedding_space.dimension,) or not np.isfinite(vector).all() or not np.any(vector):
            raise ValueError("Invalid embedding shape or values")
        cursor = conn.execute(
            """INSERT INTO cards (doc_id, item_id, creator, organizations, series_ids, source_type,
                                  published_at_ts, types, payload) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                doc.id,
                doc.item_id,
                payload.get("creator", ""),
                _json(payload.get("organizations", [])),
                _json(payload.get("series_ids", [])),
                payload.get("source_type", ""),
                payload.get("published_at_ts", 0),
                _json(payload.get("types", [])),
                _json(payload),
            ),
        )
        key = cursor.lastrowid
        conn.execute("INSERT INTO vectors VALUES (?, ?)", (key, vector.tobytes()))
        conn.execute(
            "INSERT INTO card_fts(rowid,headtext,abstracttext,extra) VALUES (?,?,?,?)", (key, *card_terms(payload))
        )
