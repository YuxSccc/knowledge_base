from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from typing import Any

from ..config import Settings
from ..storage import stable_id


def index_cleanup_target(settings: Settings) -> str:
    endpoint = (settings.es_url.rstrip("/"), settings.es_index)
    return stable_id("es_target", json.dumps(endpoint), length=64)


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


RECENT_HARD_FILTER_DAYS = 45
RECENT_DECAY_SCALE = "15d"
DEFAULT_DECAY_SCALE = "90d"
