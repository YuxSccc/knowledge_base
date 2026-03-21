from __future__ import annotations

from typing import Any

from .storage import stable_id

TOP_LEVEL_LIST_FIELDS = (
    "content_modes",
    "topics",
    "domains",
    "markets",
    "instruments",
    "entities",
    "time_horizons",
    "summary_bullets",
    "key_facts",
    "keywords",
    "quality_flags",
    "omitted_low_value_content",
)

UNIT_LIST_FIELDS = {
    "knowledge_points": (
        "conditions",
        "limitations",
        "evidence_refs",
    ),
    "theses": (
        "markets",
        "instruments",
        "evidence_refs",
    ),
    "methods": (
        "mechanism_or_steps",
        "use_cases",
        "limitations",
        "evidence_refs",
    ),
    "predictions": (
        "evidence_refs",
    ),
    "actionable_ideas": (
        "constraints",
        "evidence_refs",
    ),
    "risks": (
        "evidence_refs",
    ),
}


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
    note: dict[str, Any] = {}
    note["content_modes"] = _as_string_list(payload.get("content_modes"))
    note["creator"] = str(item.get("creator_name") or payload.get("creator") or "")
    note["title"] = str(item.get("title") or payload.get("title") or "")
    note["source_type"] = str(item.get("source_type") or payload.get("source_type") or "")
    note["source_url"] = str(item.get("source_url") or payload.get("source_url") or "")
    note["published_at"] = str(item.get("source_published_at") or payload.get("published_at") or "")
    note["analysis_as_of"] = str(payload.get("analysis_as_of") or generated_at)
    note["topics"] = _as_string_list(payload.get("topics"))
    note["domains"] = _as_string_list(payload.get("domains"))
    note["markets"] = _as_string_list(payload.get("markets"))
    note["instruments"] = _as_string_list(payload.get("instruments"))
    note["entities"] = _as_string_list(payload.get("entities"))
    note["time_horizons"] = _as_string_list(payload.get("time_horizons"))
    note["time_sensitivity"] = str(payload.get("time_sensitivity") or "unknown")
    for field in TOP_LEVEL_LIST_FIELDS:
        if field in note:
            continue
        note[field] = _as_string_list(payload.get(field))

    note["knowledge_points"] = _canonicalize_objects(payload.get("knowledge_points"), "knowledge_points")
    note["theses"] = _canonicalize_objects(payload.get("theses"), "theses")
    note["methods"] = _canonicalize_objects(payload.get("methods"), "methods")
    note["predictions"] = _canonicalize_objects(payload.get("predictions"), "predictions")
    note["actionable_ideas"] = _canonicalize_objects(payload.get("actionable_ideas"), "actionable_ideas")
    note["risks"] = _canonicalize_objects(payload.get("risks"), "risks")
    note["key_facts"] = _canonicalize_key_facts(payload.get("key_facts"))
    return note


def _canonicalize_objects(value: Any, field_name: str) -> list[dict[str, Any]]:
    rows = _as_dict_list(value)
    list_fields = UNIT_LIST_FIELDS.get(field_name, ())
    normalized: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        for key, raw_value in list(item.items()):
            if raw_value is None:
                item[key] = ""
            elif isinstance(raw_value, (str, int, float, bool)):
                item[key] = raw_value
        for key in list_fields:
            item[key] = _as_string_list(item.get(key))
        normalized.append(item)
    return normalized


def _canonicalize_key_facts(value: Any) -> list[str]:
    result: list[str] = []
    if not isinstance(value, list):
        return result
    for entry in value:
        if isinstance(entry, str):
            text = entry.strip()
        elif isinstance(entry, dict):
            text = (
                str(entry.get("statement") or entry.get("fact") or entry.get("text") or "")
            ).strip()
        else:
            text = ""
        if text and text not in result:
            result.append(text)
    return result


def build_note_units(note: dict[str, Any], *, item: dict[str, Any], created_at: str) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    base_metadata = {
        "content_modes": note.get("content_modes", []),
        "topics": note.get("topics", []),
        "domains": note.get("domains", []),
        "markets": note.get("markets", []),
        "instruments": note.get("instruments", []),
        "entities": note.get("entities", []),
        "time_horizons": note.get("time_horizons", []),
        "time_sensitivity": note.get("time_sensitivity", "unknown"),
        "keywords": note.get("keywords", []),
        "quality_flags": note.get("quality_flags", []),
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
                metadata_json={**base_metadata, "evidence_refs": []},
                created_at=created_at,
            )
        )

    for row in note.get("theses", []):
        text = "\n".join(
            line
            for line in [
                f"结论: {row.get('statement', '')}".strip(),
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
                raw_key=f"{item['item_id']}:thesis:{row.get('thesis_id') or row.get('statement')}",
                text=text,
                metadata_json={
                    **base_metadata,
                    "markets": _merge_lists(base_metadata["markets"], row.get("markets")),
                    "instruments": _merge_lists(base_metadata["instruments"], row.get("instruments")),
                    "time_horizon": str(row.get("time_horizon") or ""),
                    "confidence": str(row.get("confidence") or "unknown"),
                    "source_mode": str(row.get("source_mode") or ""),
                    "evidence_refs": _as_string_list(row.get("evidence_refs")),
                },
                created_at=created_at,
            )
        )

    for row in note.get("knowledge_points", []):
        text = "\n".join(
            line
            for line in [
                f"概念: {row.get('concept', '')}".strip(),
                f"解释: {row.get('explanation', '')}".strip(),
                f"意义: {row.get('why_it_matters', '')}".strip(),
                f"条件: {'；'.join(_as_string_list(row.get('conditions')))}".strip(),
                f"限制: {'；'.join(_as_string_list(row.get('limitations')))}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="knowledge_point",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:knowledge_point:{row.get('point_id') or row.get('concept')}",
                text=text,
                metadata_json={**base_metadata, "evidence_refs": _as_string_list(row.get("evidence_refs"))},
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
                f"限制: {'；'.join(_as_string_list(row.get('limitations')))}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="method",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:method:{row.get('method_id') or row.get('name')}",
                text=text,
                metadata_json={**base_metadata, "evidence_refs": _as_string_list(row.get("evidence_refs"))},
                created_at=created_at,
            )
        )

    for row in note.get("predictions", []):
        text = "\n".join(
            line
            for line in [
                f"预测: {row.get('statement', '')}".strip(),
                f"目标: {row.get('target', '')}".strip(),
                f"方向: {row.get('direction', '')}".strip(),
                f"时间窗口: {row.get('time_window', '')}".strip(),
                f"触发条件: {row.get('trigger', '')}".strip(),
                f"失效条件: {row.get('invalidator', '')}".strip(),
                f"置信度: {row.get('confidence', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="prediction",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:prediction:{row.get('prediction_id') or row.get('statement')}",
                text=text,
                metadata_json={
                    **base_metadata,
                    "prediction_type": str(row.get("prediction_type") or ""),
                    "target": str(row.get("target") or ""),
                    "direction": str(row.get("direction") or ""),
                    "time_window": str(row.get("time_window") or ""),
                    "confidence": str(row.get("confidence") or "unknown"),
                    "evidence_refs": _as_string_list(row.get("evidence_refs")),
                },
                created_at=created_at,
            )
        )

    for row in note.get("actionable_ideas", []):
        text = "\n".join(
            line
            for line in [
                f"行动想法: {row.get('statement', '')}".strip(),
                f"适用条件: {row.get('applicability', '')}".strip(),
                f"约束: {'；'.join(_as_string_list(row.get('constraints')))}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="actionable_idea",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:action:{row.get('idea_id') or row.get('statement')}",
                text=text,
                metadata_json={**base_metadata, "evidence_refs": _as_string_list(row.get("evidence_refs"))},
                created_at=created_at,
            )
        )

    for row in note.get("risks", []):
        text = "\n".join(
            line
            for line in [
                f"风险: {row.get('statement', '')}".strip(),
                f"类型: {row.get('type', '')}".strip(),
            ]
            if line.split(": ", 1)[-1]
        )
        units.append(
            _make_unit(
                item=item,
                unit_type="risk",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:risk:{row.get('risk_id') or row.get('statement')}",
                text=text,
                metadata_json={
                    **base_metadata,
                    "risk_type": str(row.get("type") or ""),
                    "evidence_refs": _as_string_list(row.get("evidence_refs")),
                },
                created_at=created_at,
            )
        )

    for index, fact in enumerate(note.get("key_facts", []), start=1):
        units.append(
            _make_unit(
                item=item,
                unit_type="key_fact",
                source_stage="normalized",
                raw_key=f"{item['item_id']}:fact:{index}",
                text=f"事实: {fact}",
                metadata_json={**base_metadata, "evidence_refs": []},
                created_at=created_at,
            )
        )

    return [unit for unit in units if unit["text"].strip()]


def _overview_lines(note: dict[str, Any]) -> list[str]:
    bullets = _as_string_list(note.get("summary_bullets"))
    if not bullets:
        bullets = [
            str(row.get("statement") or "").strip()
            for row in note.get("theses", [])[:3]
            if str(row.get("statement") or "").strip()
        ]
    lines = []
    if bullets:
        lines.append("核心摘要:")
        lines.extend(f"- {bullet}" for bullet in bullets[:8])
    return lines


def _merge_lists(*values: Any) -> list[str]:
    merged: list[str] = []
    for value in values:
        for item in _as_string_list(value):
            if item not in merged:
                merged.append(item)
    return merged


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
    creator = str(item.get("creator_name") or "")
    title = str(item.get("title") or "")
    header = [
        f"标题: {title}",
        f"作者: {creator}",
        f"发布时间: {item.get('source_published_at') or ''}",
        f"类型: {unit_type}",
        text.strip(),
    ]
    body = "\n".join(line for line in header if line.strip())
    return {
        "unit_id": stable_id("unit", raw_key, length=24),
        "item_id": str(item["item_id"]),
        "source_stage": source_stage,
        "unit_type": unit_type,
        "creator": creator,
        "title": title,
        "source_type": str(item.get("source_type") or ""),
        "source_url": str(item.get("source_url") or ""),
        "published_at": str(item.get("source_published_at") or ""),
        "text": body,
        "metadata_json": metadata_json,
        "created_at": created_at,
        "updated_at": created_at,
    }
