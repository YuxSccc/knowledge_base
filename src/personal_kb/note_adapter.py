from __future__ import annotations

import re
from typing import Any

SCHEMA_VERSION = 3
SUPPORTED_SCHEMA_VERSIONS = {2, 3}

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
LOCAL_DOCUMENT_SOURCE_TYPES = {"pdf_document", "markdown_document", "text_document"}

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


def canonicalize_model_note(
    markdown_text: str, *, item: dict[str, Any], generated_at: str, mode: str = "research"
) -> dict[str, Any]:
    if mode == "insights":
        payload = _parse_article(markdown_text, title=_as_string(item.get("title")))
    else:
        payload = parse_model_note_markdown(markdown_text)
    cards = payload["topic_cards"]
    inferred_creator = _inferred_creator(payload, item)
    organizations = _note_organizations(payload, item)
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
        **({"normalize_mode": mode} if mode == "insights" else {}),
        "schema_version": payload["schema_version"],
        "creator": _as_string(item.get("creator_name")),
        "inferred_creator": inferred_creator,
        "title": _as_string(item.get("title")),
        "canonical_title": payload["canonical_title"],
        "source_type": _as_string(item.get("source_type")),
        "source_url": _as_string(item.get("source_url")),
        "published_at": _as_string(item.get("source_published_at")),
        "generated_at": generated_at,
        "series": _as_dict_list(payload.get("series")),
        "organizations": organizations,
        "inferred_organizations": _inferred_organizations(payload, item),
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


def _parse_article(markdown_text: str, *, title: str) -> dict[str, Any]:
    """Keep paragraphs in reading order. The lead of each section is also its retrieval summary."""
    text = _strip_markdown_fence(markdown_text).strip()
    header, _, body = text.partition("\n")
    if header.strip() != "# Normalized Note":
        raise MarkdownNoteParseError("missing insights note header")
    sections = re.split(r"(?m)^##[ \t]+([^\n]+)$", body)
    intro = sections[0].strip()
    if intro.startswith("Canonical Title:"):
        title_line, _, intro = intro.partition("\n")
        title = title_line.split(":", 1)[1].strip() or title
    if not intro.strip() or len(sections) < 3:
        raise MarkdownNoteParseError("insights note needs an introduction and at least one section")
    cards = []
    for heading, content in zip(sections[1::2], sections[2::2]):
        if not heading.strip() or not content.strip():
            raise MarkdownNoteParseError("empty insights section")
        summary, *details = re.split(r"\n\s*\n", content.strip())
        cards.append({
            "topic": heading.strip(),
            "types": ["viewpoint"],
            "summary": summary,
            "details": details,
            "tables": [],
            "canonical_terms": [],
            "surface_terms": [],
            "instruments": [],
            "entities": [],
            "time_horizon": "",
            "evidence_refs": _dedupe(re.findall(r"\[(\d{2,}:[0-5]\d:[0-5]\d)\]", content)),
            "quality_flags": [],
        })
    _reject_visual_debug_refs([intro, *cards])
    return {
        "schema_version": SCHEMA_VERSION,
        "canonical_title": title or cards[0]["topic"],
        "source_shape": "mixed",
        "coverage_density": "unknown",
        "time_sensitivity": "unknown",
        "doc_description": "",
        "doc_summary": intro.strip(),
        "primary_topics": [card["topic"] for card in cards],
        "secondary_topics": [],
        "canonical_terms": [],
        "surface_terms": [],
        "topic_cards": cards,
        "quality_flags": [],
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
    schema_version = _parse_schema_version(top_fields.get("Schema Version"))

    source_shape = _enum_value(top_fields.get("Source Shape"), ALLOWED_SOURCE_SHAPES, "Source Shape")
    coverage_density = _enum_value(top_fields.get("Coverage Density"), ALLOWED_COVERAGE_DENSITIES, "Coverage Density")
    time_sensitivity = _enum_value(top_fields.get("Time Sensitivity"), ALLOWED_TIME_SENSITIVITIES, "Time Sensitivity")

    cards = _parse_topic_cards(sections["Topic Cards"], schema_version=schema_version)
    if not cards:
        raise MarkdownNoteParseError("at least one topic card is required")

    return {
        "canonical_title": _required_text(top_fields.get("Canonical Title"), "Canonical Title"),
        "inferred_creator": _as_string(top_fields.get("Inferred Creator")),
        "inferred_organizations": _parse_values(top_fields.get("Inferred Organizations")),
        "schema_version": schema_version,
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
    return isinstance(value, dict) and value.get("schema_version") == 2 and isinstance(value.get("topic_cards"), list)


def is_v3_structured_note(value: Any) -> bool:
    return isinstance(value, dict) and value.get("schema_version") == 3 and isinstance(value.get("topic_cards"), list)


def is_supported_structured_note(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("schema_version") in SUPPORTED_SCHEMA_VERSIONS
        and isinstance(value.get("topic_cards"), list)
    )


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


def _parse_schema_version(value: str | None) -> int:
    try:
        version = int(str(value or "").strip())
    except ValueError as exc:
        raise MarkdownNoteParseError("Schema Version must be 2 or 3") from exc
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise MarkdownNoteParseError("Schema Version must be 2 or 3")
    return version


def _parse_topic_cards(text: str, *, schema_version: int) -> list[dict[str, Any]]:
    matches = list(re.finditer(r"(?m)^### Topic:\s*(.*)$", text))
    cards: list[dict[str, Any]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end() : end].strip()
        topic = match.group(1).strip()
        card = _parse_topic_card(topic, block, schema_version=schema_version)
        if card is not None:
            cards.append(card)
    return cards


def _parse_topic_card(topic: str, block: str, *, schema_version: int) -> dict[str, Any] | None:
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
    tables_lines: list[str] = []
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
        if lowered in {"tables:", "visual tables:"}:
            mode = "tables"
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
            continue
        if mode == "tables":
            tables_lines.append(raw_line)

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
    if schema_version >= 3 and not summary:
        raise MarkdownNoteParseError(f"topic card missing Summary: {topic}")
    if not summary and not details:
        raise MarkdownNoteParseError(f"topic card has no content: {topic}")
    card = {
        "topic": topic,
        "types": types,
        "summary": summary,
        "details": details,
        "tables": _parse_markdown_tables("\n".join(tables_lines)),
        "canonical_terms": _parse_values(fields.get("Canonical Terms")),
        "surface_terms": _parse_values(fields.get("Surface Terms")),
        "instruments": _parse_values(fields.get("Instruments")),
        "entities": _parse_values(fields.get("Entities")),
        "time_horizon": _as_string(fields.get("Time Horizon")),
        "evidence_refs": _parse_values(fields.get("Evidence Refs")),
        "quality_flags": _parse_values(fields.get("Quality Flags")),
    }
    if schema_version >= 3:
        _reject_visual_debug_refs(card)
    return card


def _reject_visual_debug_refs(value: Any) -> None:
    text = json_like_text(value)
    lowered = text.lower()
    if "visual frame" in lowered or "frame_" in lowered or "scene_frames/" in lowered:
        raise MarkdownNoteParseError("V3 user-visible fields must not contain visual frame ids or paths")


def json_like_text(value: Any) -> str:
    if isinstance(value, dict):
        return "\n".join(json_like_text(item) for pair in value.items() for item in pair)
    if isinstance(value, list):
        return "\n".join(json_like_text(item) for item in value)
    return str(value or "")


def _parse_markdown_tables(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    tables: list[dict[str, Any]] = []
    pending_title = ""
    index = 0
    while index < len(lines):
        raw = lines[index].rstrip()
        line = raw.strip()
        if not line or line.lower() == "none.":
            index += 1
            continue
        title_match = re.match(r"^#{4,6}\s+(.+?)\s*$", line)
        if title_match:
            pending_title = title_match.group(1).strip()
            index += 1
            continue
        if _is_table_start(lines, index):
            headers = _parse_table_row(lines[index])
            index += 2
            rows: list[list[str]] = []
            while index < len(lines) and _looks_like_table_row(lines[index]) and not _is_table_separator(lines[index]):
                row = _parse_table_row(lines[index])
                if len(row) != len(headers):
                    raise MarkdownNoteParseError(f"invalid table row width in table: {pending_title or '<untitled>'}")
                rows.append(row)
                index += 1
            if not rows:
                raise MarkdownNoteParseError(f"table has no rows: {pending_title or '<untitled>'}")
            tables.append(
                {
                    "title": pending_title,
                    "columns": headers,
                    "rows": rows,
                    "notes": "",
                }
            )
            pending_title = ""
            continue
        if line.startswith("|"):
            raise MarkdownNoteParseError("invalid markdown table structure")
        index += 1
    return tables


def _is_table_start(lines: list[str], index: int) -> bool:
    return _looks_like_table_row(lines[index]) and index + 1 < len(lines) and _is_table_separator(lines[index + 1])


def _looks_like_table_row(line: str) -> bool:
    return "|" in line and len(_parse_table_row(line)) >= 2


def _is_table_separator(line: str) -> bool:
    cells = _parse_table_row(line)
    return len(cells) >= 2 and all(re.match(r"^:?-{3,}:?$", cell.replace(" ", "")) for cell in cells)


def _parse_table_row(line: str) -> list[str]:
    return [
        cell.replace(r"\|", "|").strip()
        for cell in line.strip().strip("|").split("|")
    ]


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


def _is_local_document_without_field(item: dict[str, Any], field: str) -> bool:
    if _as_string(item.get("source_type")) not in LOCAL_DOCUMENT_SOURCE_TYPES:
        return False
    if field == "creator":
        return not _as_string(item.get("creator_name"))
    if field == "organizations":
        return not _item_organizations(item)
    return False


def _inferred_creator(payload: dict[str, Any], item: dict[str, Any]) -> str:
    if not _is_local_document_without_field(item, "creator"):
        return ""
    return _as_string(payload.get("inferred_creator"))


def _inferred_organizations(payload: dict[str, Any], item: dict[str, Any]) -> list[str]:
    if not _is_local_document_without_field(item, "organizations"):
        return []
    return _as_string_list(payload.get("inferred_organizations"))


def _note_organizations(payload: dict[str, Any], item: dict[str, Any]) -> list[str]:
    explicit = _as_string_list(payload.get("organizations"))
    item_values = _item_organizations(item)
    inferred = _inferred_organizations(payload, item)
    return _dedupe([*explicit, *item_values, *inferred])
