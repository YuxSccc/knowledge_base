from __future__ import annotations

import re
from typing import Any

SCHEMA_VERSION = 2

ALLOWED_SOURCE_SHAPES = {
    "deep_dive",
    "roundup",
    "meeting",
    "lecture",
    "news_reaction",
    "mixed",
    "unknown",
}
ALLOWED_COVERAGE_DENSITIES = {"deep", "broad", "balanced", "shallow", "unknown"}
ALLOWED_TIME_SENSITIVITIES = {"high", "medium", "low", "unknown"}
ALLOWED_TOPIC_TYPES = {"overview", "viewpoint", "prediction", "risk", "watch", "method", "knowledge", "fact"}

REQUIRED_SECTIONS = (
    "Doc Description",
    "Doc Summary",
    "Primary Topics",
    "Secondary Topics",
    "Canonical Terms",
    "Surface Terms",
    "Topic Cards",
)


class MarkdownNoteParseError(ValueError):
    pass


def canonicalize_model_note(markdown_text: str, *, item: dict[str, Any], generated_at: str) -> dict[str, Any]:
    payload = parse_model_note_markdown(markdown_text)
    cards = payload["topic_cards"]
    canonical_terms = _dedupe(
        [
            *payload["canonical_terms"],
            *(term for card in cards for term in card["canonical_terms"]),
        ]
    )
    surface_terms = _dedupe(
        [
            *payload["surface_terms"],
            *(term for card in cards for term in card["surface_terms"]),
        ]
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "creator": _as_string(item.get("creator_name")),
        "title": _as_string(item.get("title")),
        "canonical_title": payload["canonical_title"],
        "source_type": _as_string(item.get("source_type")),
        "source_url": _as_string(item.get("source_url")),
        "published_at": _as_string(item.get("source_published_at")),
        "generated_at": generated_at,
        "series": _as_dict_list(payload.get("series")),
        "organizations": _as_string_list(payload.get("organizations")) or _item_organizations(item),
        "source_shape": payload["source_shape"],
        "coverage_density": payload["coverage_density"],
        "time_sensitivity": payload["time_sensitivity"],
        "doc_description": payload["doc_description"],
        "doc_summary": payload["doc_summary"],
        "primary_topics": payload["primary_topics"],
        "secondary_topics": payload["secondary_topics"],
        "canonical_terms": canonical_terms,
        "surface_terms": surface_terms,
        "topic_cards": cards,
        "quality_flags": payload["quality_flags"],
    }


def parse_model_note_markdown(markdown_text: str) -> dict[str, Any]:
    text = _strip_markdown_fence(markdown_text).strip()
    lines = text.splitlines()
    first = next((line.strip() for line in lines if line.strip()), "")
    if first != "# Normalized Note":
        raise MarkdownNoteParseError("model note must start with '# Normalized Note'")

    top_text, sections = _split_sections(text)
    for section in REQUIRED_SECTIONS:
        if section not in sections:
            raise MarkdownNoteParseError(f"missing required section: {section}")

    top_fields = _parse_top_fields(top_text)
    schema_version = top_fields.get("Schema Version")
    if schema_version != "2":
        raise MarkdownNoteParseError("Schema Version must be 2")

    source_shape = _enum_value(top_fields.get("Source Shape"), ALLOWED_SOURCE_SHAPES, "Source Shape")
    coverage_density = _enum_value(top_fields.get("Coverage Density"), ALLOWED_COVERAGE_DENSITIES, "Coverage Density")
    time_sensitivity = _enum_value(top_fields.get("Time Sensitivity"), ALLOWED_TIME_SENSITIVITIES, "Time Sensitivity")

    cards = _parse_topic_cards(sections["Topic Cards"])
    if not cards:
        raise MarkdownNoteParseError("at least one topic card is required")

    return {
        "canonical_title": _required_text(top_fields.get("Canonical Title"), "Canonical Title"),
        "source_shape": source_shape,
        "coverage_density": coverage_density,
        "time_sensitivity": time_sensitivity,
        "doc_description": _required_text(_plain_section(sections["Doc Description"]), "Doc Description"),
        "doc_summary": _required_text(_plain_section(sections["Doc Summary"]), "Doc Summary"),
        "primary_topics": _parse_list_section(sections["Primary Topics"]),
        "secondary_topics": _parse_list_section(sections["Secondary Topics"]),
        "canonical_terms": _parse_list_section(sections["Canonical Terms"]),
        "surface_terms": _parse_list_section(sections["Surface Terms"]),
        "topic_cards": cards,
        "quality_flags": _parse_inline_or_section_list(top_fields.get("Quality Flags"), sections.get("Quality Flags", "")),
    }


def is_v2_structured_note(value: Any) -> bool:
    return isinstance(value, dict) and value.get("schema_version") == SCHEMA_VERSION and isinstance(value.get("topic_cards"), list)


def _strip_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    stripped = re.sub(r"^```(?:markdown|md)?\s*", "", stripped)
    stripped = re.sub(r"\s*```$", "", stripped)
    return stripped


def _split_sections(text: str) -> tuple[str, dict[str, str]]:
    matches = list(re.finditer(r"(?m)^## ([^\n#]+)\s*$", text))
    if not matches:
        raise MarkdownNoteParseError("missing markdown sections")
    top_text = text[: matches[0].start()]
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        title = match.group(1).strip()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[title] = text[match.end() : end].strip()
    return top_text, sections


def _parse_top_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    required = ("Schema Version", "Canonical Title", "Source Shape", "Coverage Density", "Time Sensitivity")
    for key in required:
        if not fields.get(key):
            raise MarkdownNoteParseError(f"missing required top field: {key}")
    return fields


def _parse_topic_cards(text: str) -> list[dict[str, Any]]:
    matches = list(re.finditer(r"(?m)^### Topic:\s*(.*)$", text))
    cards: list[dict[str, Any]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end() : end].strip()
        topic = match.group(1).strip()
        card = _parse_topic_card(topic, block)
        if card is not None:
            cards.append(card)
    return cards


def _parse_topic_card(topic: str, block: str) -> dict[str, Any] | None:
    lines = block.splitlines()
    if not topic:
        for raw_line in lines:
            line = raw_line.strip()
            if line and ":" not in line and not line.startswith("-"):
                topic = line
                break

    fields: dict[str, str] = {}
    summary_lines: list[str] = []
    details_lines: list[str] = []
    mode = "fields"
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        lowered = line.lower()
        if lowered == "summary:":
            mode = "summary"
            continue
        if lowered == "details:":
            mode = "details"
            continue
        if mode == "fields":
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip()] = value.strip()
            continue
        if mode == "summary":
            summary_lines.append(_strip_bullet(line))
            continue
        if mode == "details":
            details_lines.append(_strip_bullet(line))

    summary = _collapse_lines(summary_lines)
    details = _dedupe([line for line in details_lines if line])
    if not topic and not summary and not details:
        return None
    if not topic:
        raise MarkdownNoteParseError("topic card missing Topic")
    types = _parse_values(fields.get("Types"))
    invalid_types = [value for value in types if value not in ALLOWED_TOPIC_TYPES]
    if invalid_types:
        raise MarkdownNoteParseError(f"invalid topic Types: {', '.join(invalid_types)}")
    if not summary and not details:
        raise MarkdownNoteParseError(f"topic card has no content: {topic}")
    return {
        "topic": topic,
        "types": types,
        "summary": summary,
        "details": details,
        "canonical_terms": _parse_values(fields.get("Canonical Terms")),
        "surface_terms": _parse_values(fields.get("Surface Terms")),
        "instruments": _parse_values(fields.get("Instruments")),
        "entities": _parse_values(fields.get("Entities")),
        "time_horizon": _as_string(fields.get("Time Horizon")),
        "evidence_refs": _parse_values(fields.get("Evidence Refs")),
    }


def _parse_list_section(text: str) -> list[str]:
    values: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("-", "*")):
            values.append(_strip_bullet(line))
        else:
            values.extend(_parse_values(line))
    return _dedupe(values)


def _parse_inline_or_section_list(inline: str | None, section: str) -> list[str]:
    return _dedupe([*_parse_values(inline), *_parse_list_section(section)])


def _plain_section(text: str) -> str:
    lines = [_strip_bullet(line.strip()) for line in text.splitlines() if line.strip()]
    return _collapse_lines(lines)


def _parse_values(value: str | None) -> list[str]:
    text = _as_string(value)
    if not text or text in {"-", "无", "none", "None", "null", "[]"}:
        return []
    cleaned = text.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    parts = re.split(r"[,，、;；|]", cleaned)
    return _dedupe(part.strip().strip("'\"`") for part in parts)


def _enum_value(value: str | None, allowed: set[str], field_name: str) -> str:
    text = _as_string(value)
    if text not in allowed:
        raise MarkdownNoteParseError(f"{field_name} must be one of {sorted(allowed)}")
    return text


def _required_text(value: str | None, field_name: str) -> str:
    text = _as_string(value)
    if not text:
        raise MarkdownNoteParseError(f"{field_name} is required")
    return text


def _strip_bullet(line: str) -> str:
    return re.sub(r"^\s*[-*]\s+", "", line).strip()


def _collapse_lines(lines: list[str]) -> str:
    return "\n".join(line for line in lines if line).strip()


def _as_string(value: Any, *, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _as_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return _dedupe(str(item).strip() for item in value if item is not None)


def _as_dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _dedupe(values: Any) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _item_organizations(item: dict[str, Any]) -> list[str]:
    source_native = item.get("source_native") or {}
    if not isinstance(source_native, dict):
        return []
    organization = _as_string(source_native.get("organization_name"))
    return [organization] if organization else []
