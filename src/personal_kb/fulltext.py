"""Local literal search over readable texts, independent of the hybrid retrieval index."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query

from .app import KnowledgeBaseApp
from .extract import MEDIA_SOURCE_TYPES
from .note_adapter import is_supported_structured_note
from .query_schema import QUERY_TIME_ZONE

Scope = Literal["note", "source", "meta", "all"]
ReadScope = Literal["note", "source"]
_DOCUMENTS = ("source_text.md", "source_text.txt")
_TRANSCRIPTS = ("transcript.md", "transcript.txt")
_ITEM_ID = re.compile(r"[a-zA-Z0-9_-]+")
_LOCATION = re.compile(r"(?m)^(?:#{1,6}[ \t]+([^\n]+)|\[(\d+:\d\d:\d\d|Page \d+|Section [^\]\n]+)\])")
# Only the generated preamble contains these fields. Preserve the user's document after it.
_HEADER = re.compile(r"\A# [^\n]*\n\n- Source[^\n]*\n(?:- [^\n]*\n)*\n## (?:Content|Transcript)\n\n")
_PLAIN_HEADER = re.compile(r"\ATitle: .*\nCreator: .*\nPublished At: .*\nSource URL: .*\n\n")
_REFERENCE = re.compile(r"(?im)^[ \t]*(?:- )?Source (?:URL|Ref):[^\n]*(?:\n|$)")


def _string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _table(table: dict) -> str:
    columns = _list(table.get("columns"))
    if not columns:
        return ""

    def row(values: list) -> str:
        cells = [str(cell).replace("|", r"\|") if isinstance(cell, (str, float, int)) else "" for cell in values]
        return "| " + " | ".join(cells) + " |"

    lines = [row(columns), row(["---"] * len(columns))]
    lines.extend(row(values) for values in _list(table.get("rows")) if isinstance(values, list))
    return "\n".join(lines)


def _note_text(note: dict) -> str:
    """Render only reader-facing fields. Never serialize the normalization payload."""
    parts = []

    def heading(prefix: str, value: Any) -> None:
        if title := _string(value):
            parts.append(prefix + title)

    def keywords(label: str, obj: dict, *fields: str) -> None:
        terms = dict.fromkeys(_string(s) for field in fields for s in _list(obj.get(field)) if _string(s))
        if terms:
            parts.append(label + "、".join(terms))

    heading("# ", note.get("canonical_title") or note.get("title"))
    parts.extend([_string(note.get("doc_description")), _string(note.get("doc_summary"))])
    keywords("主题：", note, "primary_topics", "secondary_topics")
    keywords("关键词：", note, "canonical_terms", "surface_terms")
    for card in note["topic_cards"]:
        if not isinstance(card, dict):
            continue
        heading("## ", card.get("topic"))
        parts.append(_string(card.get("summary")))
        parts.extend(_string(detail) for detail in _list(card.get("details")))
        for table in _list(card.get("tables")):
            if isinstance(table, dict):
                heading("### ", table.get("title"))
                parts.extend([_table(table), _string(table.get("notes"))])
        keywords("关键词：", card, "canonical_terms", "surface_terms", "entities", "instruments")
        heading("时间范围：", card.get("time_horizon"))
        keywords("出处：", card, "evidence_refs")
    return "\n\n".join(part for part in parts if part)


@dataclass(frozen=True)
class _Text:
    body: str
    folded: str

    @classmethod
    def of(cls, body: str) -> _Text:
        folded = body.casefold()
        return cls(body, folded if folded != body else body)

    def offset(self, position: int) -> int:
        # Case folding can expand characters such as ß or İ. Offsets must address the original.
        if len(self.folded) == len(self.body):
            return position
        for i, char in enumerate(self.body):
            position -= len(char.casefold())
            if position < 0:
                return i
        return len(self.body)


@dataclass(frozen=True)
class _Note:
    signature: int
    title: str = ""
    creator: str = ""
    summary: str = ""
    text: _Text | None = None


@dataclass(frozen=True)
class _Item:
    fields: dict[str, str]
    published: datetime | None
    note: _Note


_SELECT = """
    SELECT i.item_id, i.title, i.source_type, i.source_published_at AS published_at,
           CASE WHEN json_valid(i.source_native) THEN json_extract(i.source_native, '$.title_mode') END AS title_mode,
           c.display_name AS creator, n.note_json
    FROM items i
    LEFT JOIN creators c ON c.creator_id = i.creator_id
    LEFT JOIN normalized_notes n ON n.item_id = i.item_id AND n.status = 'succeeded'
"""


def _note(raw: str | None, previous: _Item | None) -> _Note:
    # Imports and repairs can replace a note without changing its updated_at.
    signature = hash(raw)
    if previous and previous.note.signature == signature:
        return previous.note
    if raw:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                body = _note_text(payload) if is_supported_structured_note(payload) else ""
                return _Note(
                    signature,
                    _string(payload.get("canonical_title")),
                    _string(payload.get("inferred_creator")),
                    _string(payload.get("doc_summary")),
                    _Text.of(body) if body else None,
                )
        except (ValueError, TypeError):
            pass
    return _Note(signature)


def _item(row: sqlite3.Row, previous: _Item | None = None) -> _Item:
    note = _note(row["note_json"], previous)
    title = note.title if row["title_mode"] == "normalize" else ""
    fields = {
        "item_id": row["item_id"],
        "title": title or row["title"],
        "creator": row["creator"] or note.creator,
        "source_type": row["source_type"],
        "published_at": row["published_at"],
    }
    try:
        published = datetime.fromisoformat(row["published_at"].replace("Z", "+00:00"))
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        published = published.astimezone(QUERY_TIME_ZONE)
    except (ValueError, OverflowError):
        published = None
    return _Item(fields, published, note)


def _snapshot(kb: KnowledgeBaseApp, item_id: str | None = None) -> list[sqlite3.Row]:
    # A separate reader cannot see an ingestion transaction that later rolls back.
    with closing(sqlite3.connect(kb.paths.meta_db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if item_id is not None:
            return conn.execute(_SELECT + " WHERE i.item_id = ?", (item_id,)).fetchall()
        return conn.execute(_SELECT + " ORDER BY i.item_id").fetchall()


class _Catalog:
    def __init__(self, kb: KnowledgeBaseApp):
        self.kb = kb
        self.lock = Lock()
        self.version = None
        self.items: dict[str, _Item] = {}

    def _version(self) -> tuple[int, int] | None:
        conn = self.kb.db.conn
        # SQLite increments data_version for other connections and total_changes for this one.
        changes = conn.total_changes
        version = conn.execute("PRAGMA data_version").fetchone()[0]
        return None if conn.in_transaction else (changes, version)

    def load(self) -> dict[str, _Item]:
        with self.lock:
            version = self._version()
            if version is not None and version == self.version:
                return self.items
            items = {
                row["item_id"]: _item(row, self.items.get(row["item_id"]))
                for row in _snapshot(self.kb)
                if _ITEM_ID.fullmatch(row["item_id"])
            }
            earliest = datetime.min.replace(tzinfo=QUERY_TIME_ZONE)
            ordered = dict(sorted(items.items(), key=lambda pair: pair[1].published or earliest, reverse=True))
            if version is not None and version == self._version():
                self.items, self.version = ordered, version
            return ordered


@contextmanager
def _directory(name: str | Path, parent: int | None = None) -> Iterator[int]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _stamp(name: str, st: os.stat_result) -> str:
    return f"{name}:{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"


def _read_source(directory: int, name: str, stamp: str) -> str:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, encoding="utf-8-sig") as stream:
        if _stamp(name, os.fstat(fd)) != stamp:
            return ""
        body = stream.read()
        if _stamp(name, os.fstat(fd)) != stamp:
            return ""
    body = _PLAIN_HEADER.sub("", _HEADER.sub("", body))
    return _REFERENCE.sub("", body)


def _source(items: Path, item: _Item, cached: tuple[str, _Text] | None = None) -> tuple[str, _Text] | None:
    item_id = item.fields["item_id"]
    is_video = item.fields["source_type"] in MEDIA_SOURCE_TYPES
    names = _TRANSCRIPTS + _DOCUMENTS if is_video else _DOCUMENTS + _TRANSCRIPTS
    # data/ itself may be relocated. Pin each directory below it and never follow item symlinks.
    try:
        with _directory(items) as root, _directory(item_id, root) as folder, _directory("extracted", folder) as src:
            for name in names:
                try:
                    st = os.stat(name, dir_fd=src, follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or not st.st_size:
                        continue
                    stamp = _stamp(name, st)
                    if cached and cached[0] == stamp:
                        return cached
                    body = _read_source(src, name, stamp)
                    if body.strip():
                        return stamp, _Text.of(body)
                except (OSError, UnicodeError):
                    continue
    except OSError:
        pass
    return None


class _Sources:
    """Read changed files on demand. Keep the searchable copy in this process only."""

    def __init__(self, kb: KnowledgeBaseApp):
        self.items = kb.paths.items_dir
        self.lock = Lock()
        self.cache: dict[str, tuple[str, _Text]] = {}

    def load(self, catalog: dict[str, _Item], selected: list[str]) -> dict[str, _Text]:
        with self.lock:
            for key in self.cache.keys() - catalog.keys():
                del self.cache[key]
            texts = {}
            for key in selected:
                source = _source(self.items, catalog[key], self.cache.get(key))
                if source:
                    self.cache[key] = source
                    texts[key] = source[1]
                else:
                    self.cache.pop(key, None)
            return texts


def _day(value: str) -> date | None:
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
    except ValueError:
        pass
    raise HTTPException(422, "Dates must use YYYY-MM-DD")


def _position(text: str, terms: list[str]) -> int:
    """Prefer an occurrence of the first term whose snippet covers other terms."""
    if not terms:
        return 0
    first, *others = terms
    best = pos = text.index(first)
    if not others:
        return best
    score = (-1, -1, -1)
    while pos >= 0:
        left, right = max(0, pos - 90), pos + len(first) + 90
        line_start = max(left, text.rfind("\n", left, pos) + 1)
        line_end = text.find("\n", pos, right)
        line = text[line_start : line_end if line_end >= 0 else right]
        window = text[left:right]
        close = text[max(0, pos - 24) : pos + len(first) + 24]
        nearby = tuple(sum(term in part for term in others) for part in (window, line, close))
        if nearby > score:
            best, score = pos, nearby
            if score == (len(others),) * 3:
                break
        pos = text.find(first, pos + len(first))
    return best


def _hit(item: _Item, scope: str, text: _Text, terms: list[str]) -> dict[str, Any]:
    start = text.offset(_position(text.folded, terms))
    body = text.body
    left = max(start - 90, 0)
    right = start + (len(terms[0]) if terms else 0) + 110
    snippet = ("…" if left else "") + body[left:right] + ("…" if right < len(body) else "")
    location = ""
    if scope != "meta":
        end = body.find("\n", start)
        for match in _LOCATION.finditer(body, 0, end if end >= 0 else len(body)):
            location = (match[1] or match[2]).strip()[:120]
    return {
        **item.fields,
        "scope": scope,
        **({"has_note": item.note.text is not None} if scope == "meta" else {}),
        "start": start,
        "snippet": snippet,
        "location": location,
        "matches": text.folded.count(terms[0]) if terms else 0,
    }


def register_fulltext_routes(app: FastAPI, kb: KnowledgeBaseApp) -> None:
    catalog = _Catalog(kb)
    sources = _Sources(kb)

    @app.get("/api/kb/search")
    def search(
        q: str = Query("", max_length=512),
        scope: Scope = "note",
        creator: str = "",
        creator_match: Literal["exact", "contains"] = "exact",
        source: str = "",
        after: str = "",
        before: str = "",
        limit: int = Query(20, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        terms = list(dict.fromkeys(q.casefold().split()))
        if not terms and scope != "meta":
            raise HTTPException(422, "A nonempty query is required")
        lower, upper = _day(after), _day(before)
        if lower and upper and lower > upper:
            raise HTTPException(422, "after must be on or before before")
        creator = creator.strip()
        folded_creator = creator.casefold()
        items = catalog.load()
        selected = []
        for key, item in items.items():
            if source and item.fields["source_type"] != source:
                continue
            if creator:
                name = item.fields["creator"]
                if creator_match == "exact" and name != creator:
                    continue
                if creator_match == "contains" and folded_creator not in name.casefold():
                    continue
            published = item.published.date() if item.published else None
            if lower and (not published or published < lower):
                continue
            if upper and (not published or published > upper):
                continue
            selected.append(key)

        originals = sources.load(items, selected) if scope in ("source", "all") else {}
        hits = []
        total = 0
        for key in selected:
            item = items[key]
            if scope == "meta":
                fields = [*item.fields.values(), item.note.summary]
                texts = [("meta", _Text.of(" · ".join(value for value in fields if value)))]
            else:
                texts = [("note", item.note.text), ("source", originals.get(key))]
            for kind, text in texts:
                if scope not in (kind, "all") or not text or not all(term in text.folded for term in terms):
                    continue
                if offset <= total < offset + limit:
                    hits.append(_hit(item, kind, text, terms))
                total += 1
        return {"hits": hits, "total": total, "limit": limit, "offset": offset}

    @app.get("/api/kb/read/{item_id}")
    def read(
        item_id: str,
        scope: ReadScope = "note",
        start: int = Query(0, ge=0),
        limit: int = Query(8000, ge=1, le=64000),
    ) -> dict[str, Any]:
        rows = _snapshot(kb, item_id) if _ITEM_ID.fullmatch(item_id) else []
        if not rows:
            raise HTTPException(404, "Item not found")
        item = _item(rows[0])
        text = item.note.text
        if scope == "source":
            source = _source(kb.paths.items_dir, item)
            text = source[1] if source else None
        if text is None:
            raise HTTPException(404, "Text not available")
        total = len(text.body)
        end = start + limit
        return {
            **item.fields,
            "scope": scope,
            "start": start,
            "text": text.body[start:end],
            "total": total,
            "next_start": end if end < total else None,
        }
