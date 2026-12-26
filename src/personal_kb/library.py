from __future__ import annotations

import json
from copy import deepcopy
from threading import Lock
from typing import Any

from .db import Database
from .item_status import item_health, local_index_status


_SOURCE_TYPE_LABELS = {
    "bilibili_video": "B站视频",
    "youtube_video": "YouTube 视频",
    "xiaohongshu_live_replay": "小红书回放",
    "tencent_meeting_recording": "腾讯会议",
    "local_video": "本地视频",
    "zsxq_pdf_document": "知识星球 PDF",
    "zsxq_talk": "知识星球长文",
    "pdf_document": "PDF 文档",
    "markdown_document": "Markdown 文档",
    "text_document": "文本",
}


class Library:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._lock = Lock()
        self._cache_version: tuple[int, int] | None = None
        self._rows: list[dict[str, Any]] = []

    def list_items(
        self,
        *,
        page: int | None = None,
        page_size: int = 50,
        q: str = "",
        source: str = "",
        creator: str = "",
        health: str = "all",
    ) -> dict[str, Any]:
        rows = self._summary_rows()
        source_types = sorted({row["source_type"] for row in rows if row["source_type"]})
        if page is None:
            return {
                "items": deepcopy(rows),
                "creators": sorted({row["creator"] for row in rows if row["creator"]}),
                "source_types": source_types,
            }

        if page_size < 1:
            raise ValueError("page_size must be positive")

        query = q.strip().lower()
        counts = {"all": 0, "ok": 0, "warn": 0, "error": 0}
        creators = set()
        matches = []
        for row in rows:
            if source not in ("", "all", row["source_type"]):
                continue
            if row["creator"]:
                creators.add(row["creator"])
            if creator not in ("", "all", row["creator"]):
                continue
            if query and query not in _search_text(row):
                continue
            counts["all"] += 1
            counts[row["health_status"]] += 1
            if health in ("all", row["health_status"]):
                matches.append(row)

        total = len(matches)
        last_page = max(1, (total + page_size - 1) // page_size)
        page = min(max(1, page), last_page)
        start = (page - 1) * page_size
        return {
            "items": deepcopy(matches[start : start + page_size]),
            "creators": sorted(creators),
            "source_types": source_types,
            "source_labels": {source_type: _source_type_label(source_type) for source_type in source_types},
            "organizations": sorted(
                {
                    organization.strip()
                    for row in rows
                    for organization in row["organizations"]
                    if isinstance(organization, str) and organization.strip()
                }
            ),
            "counts": counts,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_items": len(rows),
            "total_cards": sum(row["topic_card_count"] for row in rows),
        }

    def _summary_rows(self) -> list[dict[str, Any]]:
        with self._lock:
            version = self._version()
            if version is not None and version == self._cache_version:
                return self._rows

            rows = self._read_summary_rows()
            if version is not None and version == self._version():
                self._rows = rows
                self._cache_version = version
            return rows

    def _version(self) -> tuple[int, int] | None:
        conn = self._db.conn
        # A read on this connection can see an in-flight write that rolls back.
        if conn.in_transaction:
            return None
        total_changes = conn.total_changes
        data_version = conn.execute("PRAGMA data_version").fetchone()[0]
        if conn.in_transaction:
            return None
        return total_changes, data_version

    def _read_summary_rows(self) -> list[dict[str, Any]]:
        records = self._db.conn.execute(
            """
            SELECT items.item_id, items.title, items.source_type, items.source_url,
                   items.source_published_at, items.status, items.group_title,
                   creators.display_name AS creator_name,
                   CASE WHEN json_valid(items.source_native)
                        THEN json_extract(items.source_native, '$.title_mode')
                   END AS title_mode,
                   notes.status AS note_status, notes.error_text AS note_error,
                   notes.updated_at AS note_updated_at,
                   CASE WHEN json_valid(notes.note_json) THEN json_object(
                       'canonical_title', json_extract(notes.note_json, '$.canonical_title'),
                       'inferred_creator', json_extract(notes.note_json, '$.inferred_creator'),
                       'series', json_extract(notes.note_json, '$.series'),
                       'organizations', json_extract(notes.note_json, '$.organizations'),
                       'schema_version', json_extract(notes.note_json, '$.schema_version'),
                       'topic_card_count', json_array_length(notes.note_json, '$.topic_cards'),
                       'source_shape', json_extract(notes.note_json, '$.source_shape'),
                       'coverage_density', json_extract(notes.note_json, '$.coverage_density'),
                       'doc_summary', json_extract(notes.note_json, '$.doc_summary'),
                       'primary_topics', json_extract(notes.note_json, '$.primary_topics')
                   ) ELSE '{}' END AS note_summary,
                   index_status.status AS index_status, index_status.error_text AS index_error,
                   index_status.note_updated_at AS index_note_updated_at
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            LEFT JOIN normalized_notes AS notes ON notes.item_id = items.item_id
            LEFT JOIN item_index_status AS index_status
                ON index_status.item_id = items.item_id AND index_status.backend = 'sqlite'
            ORDER BY items.source_published_at DESC, items.sequence_no ASC, items.title ASC, items.item_id ASC
            """
        )
        rows = []
        for record in records:
            item = dict(record)
            item["source_native"] = {"title_mode": item["title_mode"]}
            note_json = json.loads(item["note_summary"])
            note = {
                "status": item["note_status"],
                "error_text": item["note_error"],
                "updated_at": item["note_updated_at"],
                "note_json": note_json,
            }
            index_status = {
                "status": item["index_status"],
                "error_text": item["index_error"],
                "note_updated_at": item["index_note_updated_at"],
            }
            rows.append(
                item_summary(item, note, index_status, topic_card_count=note_json.get("topic_card_count") or 0)
            )
        return rows


def _search_text(row: dict[str, Any]) -> str:
    fields = ("title", "creator", "item_id", "source_type", "doc_summary")
    return " ".join(str(row[field] or "") for field in fields).lower()


def item_summary(
    item: dict[str, Any],
    note: dict[str, Any] | None,
    index_status: dict[str, Any] | None = None,
    *,
    topic_card_count: int | None = None,
) -> dict[str, Any]:
    note_json = (note or {}).get("note_json") or {}
    index_status = local_index_status(index_status)
    health = item_health(item, note, index_status)
    if topic_card_count is None:
        topic_card_count = len(note_json.get("topic_cards") or [])
    return {
        "item_id": item.get("item_id"),
        "title": _display_item_title(item, note_json),
        "creator": item.get("creator_name") or note_json.get("inferred_creator") or "",
        "creator_inferred": bool(not item.get("creator_name") and note_json.get("inferred_creator")),
        "source_type": item.get("source_type") or "",
        "source_type_label": _source_type_label(str(item.get("source_type") or "")),
        "source_url": item.get("source_url") or "",
        "published_at": item.get("source_published_at") or "",
        "status": item.get("status") or "",
        "group_title": item.get("group_title") or "",
        "series": note_json.get("series") or [],
        "organizations": note_json.get("organizations") or [],
        "normalized_status": (note or {}).get("status") or "missing",
        "normalized_error": (note or {}).get("error_text") or "",
        "index_status": (index_status or {}).get("status") or "missing",
        "index_error": (index_status or {}).get("error_text") or "",
        "health_status": health["status"],
        "health_label": health["label"],
        "health_reason": health["reason"],
        "can_resume": health["can_resume"],
        "resume_from": health["resume_from"],
        "schema_version": note_json.get("schema_version"),
        "topic_card_count": topic_card_count,
        "source_shape": note_json.get("source_shape") or "",
        "coverage_density": note_json.get("coverage_density") or "",
        "doc_summary": note_json.get("doc_summary") or "",
        "primary_topics": note_json.get("primary_topics") or [],
    }


def _display_item_title(item: dict[str, Any], note_json: dict[str, Any]) -> str:
    source_native = item.get("source_native") or {}
    title_mode = source_native.get("title_mode") if isinstance(source_native, dict) else None
    if title_mode == "normalize":
        canonical_title = str(note_json.get("canonical_title") or "").strip()
        if canonical_title:
            return canonical_title
    return str(item.get("title") or "")


def _source_type_label(source_type: str) -> str:
    return _SOURCE_TYPE_LABELS.get(source_type, source_type)
