from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import AppPaths
from .db import Database
from .normalization.batch_store import NormalizeBatchStore
from .storage import item_paths, write_json
from .utils import utc_now_iso


@dataclass(frozen=True)
class SeriesDefinition:
    series_id: str
    name: str
    description: str
    classifier_description: str
    organization_name: str | None
    creators: tuple[str, ...]
    source_types: tuple[str, ...]
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.series_id,
            "name": self.name,
            "description": self.description,
            "query_description": self.description,
            "classifier_description": self.classifier_description,
            "creators": list(self.creators),
            "source_types": list(self.source_types),
            "enabled": self.enabled,
        }
        if self.organization_name:
            payload["organization_name"] = self.organization_name
        return payload


SERIES_DEFINITIONS: tuple[SeriesDefinition, ...] = ()


def get_series_definition(series_id: str, db: Database | None = None) -> SeriesDefinition | None:
    for definition in list_series_definitions(db):
        if definition.series_id == series_id:
            return definition
    return None


def list_series_definitions(db: Database | None = None, *, include_disabled: bool = False) -> list[SeriesDefinition]:
    defaults = {definition.series_id: definition for definition in SERIES_DEFINITIONS}
    if db is None:
        return [definition for definition in defaults.values() if include_disabled or definition.enabled]

    merged = dict(defaults)
    for row in db.list_series_definitions(include_disabled=include_disabled):
        definition = _definition_from_row(row)
        merged[definition.series_id] = definition
    return [
        definition
        for definition in sorted(merged.values(), key=lambda item: item.name.casefold())
        if include_disabled or definition.enabled
    ]


def classify_item_series(item: dict[str, Any], note_json: dict[str, Any], db: Database | None = None) -> list[SeriesDefinition]:
    """Temporary deterministic bootstrap classifier.

    The public contract is the returned series metadata. The internal checks here
    are intentionally not exposed as registry fields so a later LLM classifier can
    replace this function without changing downstream interfaces.
    """

    matches: list[SeriesDefinition] = []
    source_type = str(item.get("source_type") or "").strip()
    creator = str(item.get("creator_name") or "").strip()
    title = str(item.get("title") or "").strip()
    source_native = item.get("source_native") or {}
    if not isinstance(source_native, dict):
        source_native = {}
    file_name = str(source_native.get("file_name") or "").strip()
    group_id = str(source_native.get("group_id") or "").strip()
    group_name = str(source_native.get("group_name") or item.get("group_title") or "").strip()

    note_blob = "\n".join(
        [
            str(note_json.get("canonical_title") or ""),
            str(note_json.get("doc_description") or ""),
            str(note_json.get("doc_summary") or ""),
            " ".join(str(value or "") for value in note_json.get("primary_topics") or []),
        ]
    )
    text_blob = f"{title}\n{file_name}\n{group_name}\n{note_blob}"
    for definition in list_series_definitions(db):
        if _definition_matches_item(
            definition,
            source_type=source_type,
            creator=creator,
            text_blob=text_blob,
        ):
            matches.append(definition)

    return _dedupe_series(matches)


def apply_series_metadata(note_json: dict[str, Any], series: list[SeriesDefinition], item: dict[str, Any]) -> dict[str, Any]:
    updated = dict(note_json)
    series_payload = [definition.to_dict() for definition in series]
    organizations = _dedupe_strings(
        [
            *(str(definition.organization_name or "").strip() for definition in series),
            *_item_organizations(item),
        ]
    )
    updated["series"] = series_payload
    updated["organizations"] = organizations
    return updated


class SeriesClassifier:
    def __init__(self, *, root: Path, db: Database) -> None:
        self.paths = AppPaths.from_root(root)
        self.batch_store = NormalizeBatchStore(self.paths)
        self.db = db

    def classify_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            note = self.db.get_normalized_note(item_id)
            if not note or note.get("status") != "succeeded":
                results.append({"item_id": item_id, "status": "skipped", "reason": "missing_normalized_note"})
                continue
            note_json = note.get("note_json")
            if not isinstance(note_json, dict):
                results.append({"item_id": item_id, "status": "skipped", "reason": "invalid_note_json"})
                continue
            series = classify_item_series(item, note_json, self.db)
            updated_note = apply_series_metadata(note_json, series, item)
            changed = updated_note != note_json
            if changed and not self._write_note(note_row=note, note_json=updated_note):
                results.append({"item_id": item_id, "status": "skipped", "reason": "normalized_note_changed"})
                continue
            results.append(
                {
                    "item_id": item_id,
                    "status": "updated" if changed else "skipped",
                    "reason": None if changed else "unchanged",
                    "series": [definition.to_dict() for definition in series],
                    "organizations": updated_note.get("organizations") or [],
                }
            )
        return results

    def _write_note(self, *, note_row: dict[str, Any], note_json: dict[str, Any]) -> bool:
        item_id = note_row["item_id"]
        # Keep deletion and normalization out until the file matches the accepted revision.
        with self.batch_store.item_lock(item_id, blocking=True):
            if not self.db.update_normalized_note_json(snapshot=note_row, note_json=note_json, updated_at=utc_now_iso()):
                return False
            write_json(item_paths(self.paths, item_id).normalized_dir / "structured_note.json", note_json)
            return True


def _item_organizations(item: dict[str, Any]) -> list[str]:
    source_native = item.get("source_native") or {}
    if not isinstance(source_native, dict):
        return []
    values: list[str] = []
    organization = str(source_native.get("organization_name") or "").strip()
    if organization:
        values.append(organization)
    return values


def _dedupe_series(series: list[SeriesDefinition]) -> list[SeriesDefinition]:
    seen: set[str] = set()
    result: list[SeriesDefinition] = []
    for definition in series:
        if definition.series_id in seen:
            continue
        seen.add(definition.series_id)
        result.append(definition)
    return result


def _definition_matches_item(
    definition: SeriesDefinition,
    *,
    source_type: str,
    creator: str,
    text_blob: str,
) -> bool:
    if definition.source_types and source_type not in definition.source_types:
        return False
    if definition.creators and creator not in definition.creators:
        return False
    tokens = _series_match_tokens(definition)
    normalized_blob = text_blob.casefold()
    return any(token and token.casefold() in normalized_blob for token in tokens)


def _series_match_tokens(definition: SeriesDefinition) -> list[str]:
    tokens = [definition.name, definition.series_id.replace("_", " "), definition.series_id.replace("-", " ")]
    for creator in definition.creators:
        creator = creator.strip()
        if creator and definition.name.startswith(creator):
            stripped = definition.name.removeprefix(creator).strip()
            if stripped:
                tokens.append(stripped)
    return _dedupe_strings(tokens)


def _dedupe_strings(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _definition_from_row(row: dict[str, Any]) -> SeriesDefinition:
    creators = row.get("creators_json") or row.get("creators") or []
    source_types = row.get("source_types_json") or row.get("source_types") or []
    return SeriesDefinition(
        series_id=str(row.get("series_id") or "").strip(),
        name=str(row.get("name") or "").strip(),
        description=str(row.get("query_description") or row.get("description") or "").strip(),
        classifier_description=str(row.get("classifier_description") or "").strip(),
        organization_name=str(row.get("organization_name") or "").strip() or None,
        creators=tuple(str(value or "").strip() for value in creators if str(value or "").strip()) if isinstance(creators, list) else (),
        source_types=tuple(str(value or "").strip() for value in source_types if str(value or "").strip())
        if isinstance(source_types, list)
        else (),
        enabled=bool(row.get("enabled", 1)),
    )
