from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from personal_kb.db import Database, _decode_json_fields
from personal_kb.note_adapter import is_supported_structured_note
from personal_kb.query_catalog_curations import CREATOR_CURATIONS, SERIES_CURATIONS
from personal_kb.query_schema import (
    ALLOWED_FOCUS_TYPES,
    CreatorCatalogEntry,
    QueryParserCatalog,
    SeriesCatalogEntry,
)
from personal_kb.series import list_series_definitions


def build_query_parser_catalog(db: Database) -> tuple[QueryParserCatalog, dict[str, Any]]:
    queryable_items = _list_queryable_items(db)
    creators = db.list_creators()
    creators_catalog, creators_manifest = _build_creators_catalog(queryable_items, creators)
    series_catalog, series_manifest = _build_series_catalog(queryable_items, db)
    organization_catalog = _build_organization_catalog(queryable_items, creators_catalog, series_catalog)
    source_type_catalog = sorted({str(item["source_type"]).strip() for item in queryable_items if item.get("source_type")})
    focus_type_catalog = sorted(ALLOWED_FOCUS_TYPES)

    catalog = QueryParserCatalog(
        creators_catalog=creators_catalog,
        series_catalog=series_catalog,
        organization_catalog=organization_catalog,
        source_type_catalog=source_type_catalog,
        focus_type_catalog=focus_type_catalog,
    )
    manifest = {
        "queryable_item_pool": {
            "count": len(queryable_items),
            "source_type_counts": _count_by(queryable_items, "source_type"),
            "published_at_range": _date_range(queryable_items),
        },
        "creators_selection": creators_manifest,
        "series_selection": series_manifest,
        "organization_selection": {
            "strategy": [
                "Organizations are stable item or series metadata, not aliases.",
                "Use an organization only when the user wording clearly points to it.",
            ],
            "values": organization_catalog,
        },
        "source_type_selection": {
            "strategy": [
                "Only include source types that currently have at least one normalized+succeeded item.",
                "Source type values are data-driven from the current queryable item pool, not free-form text.",
            ],
            "values": source_type_catalog,
        },
        "focus_type_selection": {
            "strategy": [
                "Focus types correspond to Normalize topic card Types.",
                "Only fill this field when query intent is very clear; otherwise leave it empty to avoid reducing recall.",
            ],
            "values": focus_type_catalog,
        },
        "topics_selection": {
            "strategy": [
                "No closed topic catalog in v1.",
                "topics stays open-ended and should be generated from the query itself.",
            ]
        },
    }
    return catalog, manifest


def _list_queryable_items(db: Database) -> list[dict[str, Any]]:
    rows = db.conn.execute(
        """
        SELECT items.*, creators.display_name AS creator_name
             , normalized_notes.note_json
        FROM items
        JOIN normalized_notes ON normalized_notes.item_id = items.item_id
        LEFT JOIN creators ON creators.creator_id = items.creator_id
        WHERE normalized_notes.status = 'succeeded'
        ORDER BY items.source_published_at DESC, items.sequence_no ASC, items.title ASC
        """
    ).fetchall()
    items = [_decode_json_fields(row, ("source_native", "note_json")) for row in rows]
    return [item for item in items if is_supported_structured_note(item.get("note_json"))]


def _build_creators_catalog(
    queryable_items: list[dict[str, Any]],
    creators: list[dict[str, Any]],
) -> tuple[list[CreatorCatalogEntry], dict[str, Any]]:
    creator_source_types: dict[str, set[str]] = defaultdict(set)
    referenced_creator_ids: set[str] = set()
    for item in queryable_items:
        creator_id = str(item.get("creator_id") or "").strip()
        if not creator_id:
            continue
        referenced_creator_ids.add(creator_id)
        source_type = str(item.get("source_type") or "").strip()
        if source_type:
            creator_source_types[creator_id].add(source_type)

    grouped: dict[str, dict[str, Any]] = {}
    for creator in creators:
        creator_id = str(creator.get("creator_id") or "").strip()
        if creator_id not in referenced_creator_ids:
            continue
        display_name = str(creator.get("display_name") or "").strip()
        if not display_name:
            continue
        creator_curated = CREATOR_CURATIONS.get(display_name, {})
        canonical_display_name = str(creator_curated.get("canonical_display_name") or display_name).strip() or display_name
        group = grouped.setdefault(
            canonical_display_name,
            {
                "display_name": canonical_display_name,
                "aliases": set(),
                "source_types": set(),
                "creator_ids": [],
                "organization_names": set(),
            },
        )
        group["aliases"].add(display_name)
        for alias in creator_curated.get("aliases") or []:
            alias_text = str(alias or "").strip()
            if alias_text:
                group["aliases"].add(alias_text)
        organization_name = str(creator_curated.get("organization_name") or "").strip()
        if organization_name:
            group["organization_names"].add(organization_name)
        source_native = creator.get("source_native") or {}
        for alias in source_native.get("aliases") or []:
            alias_text = str(alias or "").strip()
            if alias_text:
                group["aliases"].add(alias_text)
        group["creator_ids"].append(creator_id)
        group["source_types"].update(creator_source_types.get(creator_id, set()))

    entries: list[CreatorCatalogEntry] = []
    manifest_entries: list[dict[str, Any]] = []
    for display_name in sorted(grouped, key=str.casefold):
        payload = grouped[display_name]
        aliases = sorted((alias for alias in payload["aliases"] if alias != display_name), key=str.casefold)
        source_types = sorted(payload["source_types"], key=str.casefold)
        creator_curated = CREATOR_CURATIONS.get(display_name, {})
        organization_names = set(payload.get("organization_names") or set())
        if creator_curated.get("organization_name"):
            organization_names.add(str(creator_curated.get("organization_name") or "").strip())
        organization_name = sorted((value for value in organization_names if value), key=str.casefold)[0] if organization_names else None
        entries.append(
            CreatorCatalogEntry(
                display_name=display_name,
                aliases=aliases,
                source_types=source_types,
                organization_name=organization_name,
            )
        )
        manifest_entries.append(
            {
                "display_name": display_name,
                "aliases": aliases,
                "source_types": source_types,
                "organization_name": organization_name,
            }
        )
    manifest = {
        "strategy": [
            "Creator comes from the source metadata attached to the work itself, so one real person may still appear under multiple platform-specific names.",
            "Aliases should be rare and deliberate. They are only for stable alternate names, short forms, or cross-platform name variants that really refer to the same person.",
            "If the user wording clearly points to a known creator despite a minor typo or a close alternate name, the parser may still choose that creator with high confidence.",
        ],
        "entries": manifest_entries,
    }
    return entries, manifest


def _build_series_catalog(queryable_items: list[dict[str, Any]], db: Database) -> tuple[list[SeriesCatalogEntry], dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for item in queryable_items:
        note_json = item.get("note_json") or {}
        if not isinstance(note_json, dict):
            continue
        for row in note_json.get("series") or []:
            if not isinstance(row, dict):
                continue
            series_id = str(row.get("id") or "").strip()
            name = str(row.get("name") or "").strip()
            if not series_id or not name:
                continue
            _add_series_evidence(
                grouped,
                series_id=series_id,
                name=name,
                creator_name=str(item.get("creator_name") or "").strip(),
                source_type=str(item.get("source_type") or "").strip(),
            )

    definitions = list_series_definitions(db)
    for definition in definitions:
        key = definition.series_id
        grouped.setdefault(
            key,
            {
                "series_id": definition.series_id,
                "name": definition.name,
                "creators": set(definition.creators),
                "source_types": set(definition.source_types),
            },
        )

    entries: list[SeriesCatalogEntry] = []
    manifest_entries: list[dict[str, Any]] = []
    for series_id in sorted(grouped, key=str.casefold):
        payload = grouped[series_id]
        name = str(payload["name"])
        creators = sorted(payload["creators"], key=str.casefold)
        source_types = sorted(payload["source_types"], key=str.casefold)
        definition = next((entry for entry in definitions if entry.series_id == series_id), None)
        series_curated = SERIES_CURATIONS.get(name, {})
        organization_name = (
            str((definition.organization_name if definition else None) or series_curated.get("organization_name") or "").strip()
            or None
        )
        description = str((definition.description if definition else None) or series_curated.get("description") or "").strip() or None
        entries.append(
            SeriesCatalogEntry(
                series_id=series_id,
                name=name,
                creators=creators,
                source_types=source_types,
                organization_name=organization_name,
                description=description,
            )
        )
        manifest_entries.append(
            {
                "id": series_id,
                "name": name,
                "creators": creators,
                "source_types": source_types,
                "organization_name": organization_name,
                "description": description,
                "origin": "curated" if description or organization_name else "corpus-backed",
            }
        )
    manifest = {
        "strategy": [
            "Series is a user-facing collection with a stable pattern and a core purpose, not a loose keyword bucket.",
            "Series names may come from explicit metadata, or from narrow corpus rules when the pattern is already stable enough to be treated as a named series.",
            "If a series matters enough to be queried often, it should eventually have a short human-maintained description that explains what it is.",
        ],
        "entries": manifest_entries,
    }
    return entries, manifest


def _add_series_evidence(
    grouped: dict[str, dict[str, Any]],
    *,
    series_id: str,
    name: str,
    creator_name: str,
    source_type: str,
) -> None:
    payload = grouped.setdefault(
        series_id,
        {
            "series_id": series_id,
            "name": name,
            "creators": set(),
            "source_types": set(),
        },
    )
    if creator_name:
        payload["creators"].add(creator_name)
    if source_type:
        payload["source_types"].add(source_type)


def _count_by(items: list[dict[str, Any]], field: str) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        key = str(item.get(field) or "").strip()
        if key:
            counts[key] += 1
    return dict(sorted(counts.items(), key=lambda pair: pair[0].casefold()))


def _date_range(items: list[dict[str, Any]]) -> dict[str, str | None]:
    values: list[str] = []
    for item in items:
        text = str(item.get("source_published_at") or "").strip()
        if not text:
            continue
        try:
            values.append(date.fromisoformat(text[:10]).isoformat())
        except ValueError:
            continue
    if not values:
        return {"gte": None, "lte": None}
    return {"gte": min(values), "lte": max(values)}


def _build_organization_catalog(
    queryable_items: list[dict[str, Any]],
    creators: list[CreatorCatalogEntry],
    series: list[SeriesCatalogEntry],
) -> list[str]:
    values: list[str] = []
    for entry in creators:
        if entry.organization_name:
            values.append(entry.organization_name)
    for entry in series:
        if entry.organization_name:
            values.append(entry.organization_name)
    for item in queryable_items:
        note_json = item.get("note_json") or {}
        if isinstance(note_json, dict):
            for value in note_json.get("organizations") or []:
                text = str(value or "").strip()
                if text:
                    values.append(text)
        source_native = item.get("source_native") or {}
        if isinstance(source_native, dict):
            text = str(source_native.get("organization_name") or "").strip()
            if text:
                values.append(text)
    result: list[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return sorted(result, key=str.casefold)
