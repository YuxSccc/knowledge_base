from __future__ import annotations

from typing import Any

from .storage import stable_id

TOP_LEVEL_LIST_FIELDS = (
    "content_modes",
    "summary_bullets",
    "quality_flags",
)

UNIT_SCHEMAS: dict[str, dict[str, tuple[str, ...]]] = {
    "knowledge_points": {
        "required_string_fields": ("concept", "explanation"),
        "string_fields": ("concept", "explanation", "why_it_matters", "time_horizon"),
        "list_fields": ("domains", "instruments", "entities", "keywords", "evidence_refs"),
    },
    "theses": {
        "required_string_fields": ("statement",),
        "string_fields": ("statement", "logic", "time_horizon", "confidence"),
        "list_fields": ("domains", "instruments", "entities", "keywords", "evidence_refs"),
    },
    "methods": {
        "required_string_fields": ("name",),
        "string_fields": ("name", "time_horizon"),
        "list_fields": (
            "mechanism_or_steps",
            "use_cases",
            "domains",
            "instruments",
            "entities",
            "keywords",
            "evidence_refs",
        ),
    },
    "predictions": {
        "required_string_fields": ("statement",),
        "string_fields": (
            "statement",
            "target_instrument",
            "direction",
            "target_level",
            "time_window",
            "logic",
            "time_horizon",
            "confidence",
        ),
        "list_fields": ("domains", "instruments", "entities", "keywords", "evidence_refs"),
    },
    "watch_items": {
        "required_string_fields": ("statement",),
        "string_fields": ("statement", "why_watch", "trigger_or_date", "time_horizon"),
        "list_fields": ("domains", "instruments", "entities", "keywords", "evidence_refs"),
    },
    "risks": {
        "required_string_fields": ("statement",),
        "string_fields": ("statement", "type", "time_horizon"),
        "list_fields": ("domains", "instruments", "entities", "keywords", "evidence_refs"),
    },
    "key_facts": {
        "required_string_fields": ("statement",),
        "string_fields": ("statement", "time_horizon"),
        "list_fields": ("domains", "instruments", "entities", "keywords", "evidence_refs"),
    },
}


def _as_string(value: Any, *, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _as_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        if item is None:
            continue
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _as_dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def canonicalize_structured_note(payload: dict[str, Any], *, item: dict[str, Any], generated_at: str) -> dict[str, Any]:
    note: dict[str, Any] = {
        "creator": _as_string(item.get("creator_name")),
        "title": _as_string(item.get("title")),
        "source_type": _as_string(item.get("source_type")),
        "source_url": _as_string(item.get("source_url")),
        "published_at": _as_string(item.get("source_published_at")),
        "generated_at": generated_at,
        "time_sensitivity": _as_string(payload.get("time_sensitivity"), default="unknown"),
    }
    for field in TOP_LEVEL_LIST_FIELDS:
        note[field] = _as_string_list(payload.get(field))
    for field_name in UNIT_SCHEMAS:
        note[field_name] = _canonicalize_objects(payload.get(field_name), field_name)
    return note


def _canonicalize_objects(value: Any, field_name: str) -> list[dict[str, Any]]:
    rows = _as_dict_list(value)
    schema = UNIT_SCHEMAS[field_name]
    required_string_fields = schema["required_string_fields"]
    string_fields = schema["string_fields"]
    list_fields = schema["list_fields"]
    normalized: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for key in string_fields:
            if key == "confidence":
                item[key] = _as_string(row.get(key), default="unknown")
            else:
                item[key] = _as_string(row.get(key))
        for key in list_fields:
            item[key] = _as_string_list(row.get(key))
        if _row_has_content(item, required_string_fields=required_string_fields):
            normalized.append(item)
    return normalized


def _row_has_content(
    row: dict[str, Any],
    *,
    required_string_fields: tuple[str, ...],
) -> bool:
    for key in required_string_fields:
        value = row.get(key)
        if isinstance(value, list) and _as_string_list(value):
            return True
        if _as_string(value):
            return True
    return False


def build_note_units(note: dict[str, Any], *, item: dict[str, Any], created_at: str) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    common_metadata = {
        "content_modes": _as_string_list(note.get("content_modes")),
        "time_sensitivity": _as_string(note.get("time_sensitivity"), default="unknown"),
        "quality_flags": _as_string_list(note.get("quality_flags")),
    }

    overview_lines = _overview_lines(note)
    if overview_lines:
        units.append(
            _make_unit(
                item=item,
                unit_type="item_overview",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:item_overview",
                text="\n".join(overview_lines),
                metadata_json={
                    **common_metadata,
                    "domains": [],
                    "instruments": [],
                    "entities": [],
                    "time_horizon": "",
                    "keywords": [],
                    "evidence_refs": [],
                },
                created_at=created_at,
            )
        )

    for row in note.get("theses", []):
        text = "\n".join(
            line
            for line in [
                f"观点: {row.get('statement', '')}".strip(),
                f"逻辑: {row.get('logic', '')}".strip(),
                f"时间尺度: {row.get('time_horizon', '')}".strip(),
                f"置信度: {row.get('confidence', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="thesis",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:thesis:{row.get('statement')}",
                text=text,
                metadata_json=_unit_metadata(common_metadata, row, extra={"confidence": _as_string(row.get("confidence"), default="unknown")}),
                created_at=created_at,
            )
        )

    for row in note.get("knowledge_points", []):
        text = "\n".join(
            line
            for line in [
                f"知识点: {row.get('concept', '')}".strip(),
                f"解释: {row.get('explanation', '')}".strip(),
                f"意义: {row.get('why_it_matters', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="knowledge_point",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:knowledge_point:{row.get('concept')}",
                text=text,
                metadata_json=_unit_metadata(common_metadata, row),
                created_at=created_at,
            )
        )

    for row in note.get("methods", []):
        text = "\n".join(
            line
            for line in [
                f"方法: {row.get('name', '')}".strip(),
                f"步骤/机制: {'；'.join(_as_string_list(row.get('mechanism_or_steps')))}".strip(),
                f"适用场景: {'；'.join(_as_string_list(row.get('use_cases')))}".strip(),
                f"时间尺度: {row.get('time_horizon', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="method",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:method:{row.get('name')}",
                text=text,
                metadata_json=_unit_metadata(common_metadata, row),
                created_at=created_at,
            )
        )

    for row in note.get("predictions", []):
        text = "\n".join(
            line
            for line in [
                f"预测: {row.get('statement', '')}".strip(),
                f"标的: {row.get('target_instrument', '')}".strip(),
                f"方向: {row.get('direction', '')}".strip(),
                f"目标位: {row.get('target_level', '')}".strip(),
                f"时间窗口: {row.get('time_window', '')}".strip(),
                f"逻辑: {row.get('logic', '')}".strip(),
                f"时间尺度: {row.get('time_horizon', '')}".strip(),
                f"置信度: {row.get('confidence', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="prediction",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:prediction:{row.get('statement')}",
                text=text,
                metadata_json=_unit_metadata(
                    common_metadata,
                    row,
                    extra={
                        "target_instrument": _as_string(row.get("target_instrument")),
                        "direction": _as_string(row.get("direction")),
                        "target_level": _as_string(row.get("target_level")),
                        "time_window": _as_string(row.get("time_window")),
                        "confidence": _as_string(row.get("confidence"), default="unknown"),
                    },
                ),
                created_at=created_at,
            )
        )

    for row in note.get("watch_items", []):
        text = "\n".join(
            line
            for line in [
                f"观测点: {row.get('statement', '')}".strip(),
                f"关注原因: {row.get('why_watch', '')}".strip(),
                f"触发/时间: {row.get('trigger_or_date', '')}".strip(),
                f"时间尺度: {row.get('time_horizon', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="watch_item",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:watch_item:{row.get('statement')}",
                text=text,
                metadata_json=_unit_metadata(
                    common_metadata,
                    row,
                    extra={"trigger_or_date": _as_string(row.get("trigger_or_date"))},
                ),
                created_at=created_at,
            )
        )

    for row in note.get("risks", []):
        text = "\n".join(
            line
            for line in [
                f"风险: {row.get('statement', '')}".strip(),
                f"类型: {row.get('type', '')}".strip(),
                f"时间尺度: {row.get('time_horizon', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="risk",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:risk:{row.get('statement')}",
                text=text,
                metadata_json=_unit_metadata(
                    common_metadata,
                    row,
                    extra={"risk_type": _as_string(row.get("type"))},
                ),
                created_at=created_at,
            )
        )

    for row in note.get("key_facts", []):
        text = "\n".join(
            line
            for line in [
                f"事实: {row.get('statement', '')}".strip(),
                f"时间尺度: {row.get('time_horizon', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="key_fact",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:key_fact:{row.get('statement')}",
                text=text,
                metadata_json=_unit_metadata(common_metadata, row),
                created_at=created_at,
            )
        )

    return [unit for unit in units if unit["text"].strip()]


def _overview_lines(note: dict[str, Any]) -> list[str]:
    bullets = _as_string_list(note.get("summary_bullets"))
    if not bullets:
        bullets = [
            _as_string(row.get("statement"))
            for row in note.get("theses", [])[:3]
            if _as_string(row.get("statement"))
        ]
    return [f"- {bullet}" for bullet in bullets[:8]]


def _unit_metadata(common_metadata: dict[str, Any], row: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = {
        **common_metadata,
        "domains": _as_string_list(row.get("domains")),
        "instruments": _as_string_list(row.get("instruments")),
        "entities": _as_string_list(row.get("entities")),
        "time_horizon": _as_string(row.get("time_horizon")),
        "keywords": _as_string_list(row.get("keywords")),
        "evidence_refs": _as_string_list(row.get("evidence_refs")),
    }
    if extra:
        payload.update(extra)
    return payload


def _make_unit(
    *,
    item: dict[str, Any],
    unit_type: str,
    source_stage: str,
    raw_key: str,
    text: str,
    metadata_json: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    creator = _as_string(item.get("creator_name"))
    title = _as_string(item.get("title"))
    body = "\n".join(
        line
        for line in [
            f"标题: {title}",
            f"作者: {creator}",
            f"发布时间: {_as_string(item.get('source_published_at'))}",
            f"类型: {unit_type}",
            text.strip(),
        ]
        if line.strip()
    )
    return {
        "unit_id": stable_id("unit", raw_key, length=24),
        "item_id": str(item["item_id"]),
        "source_stage": source_stage,
        "unit_type": unit_type,
        "creator": creator,
        "title": title,
        "source_type": _as_string(item.get("source_type")),
        "source_url": _as_string(item.get("source_url")),
        "published_at": _as_string(item.get("source_published_at")),
        "text": body,
        "metadata_json": metadata_json,
        "created_at": created_at,
        "updated_at": created_at,
    }
