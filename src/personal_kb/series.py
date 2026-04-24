from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .db import Database
from .storage import write_json
from .utils import utc_now_iso


@dataclass(frozen=True)
class SeriesDefinition:
    series_id: str
    name: str
    description: str
    organization_name: str | None
    creators: tuple[str, ...]
    source_types: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.series_id,
            "name": self.name,
            "description": self.description,
            "creators": list(self.creators),
            "source_types": list(self.source_types),
        }
        if self.organization_name:
            payload["organization_name"] = self.organization_name
        return payload


SERIES_DEFINITIONS: tuple[SeriesDefinition, ...] = (
    SeriesDefinition(
        series_id="weekly_wrap",
        name="WEEKLY WRAP",
        description="地平线每周周末发布的 PDF 周报，涵盖全球市场和多资产观点。",
        organization_name="地平线",
        creators=("Ariston",),
        source_types=("zsxq_pdf_document",),
    ),
    SeriesDefinition(
        series_id="zhiyi_weekly_meeting",
        name="之亦周会",
        description="之亦的腾讯会议周会录制，通常讨论股票、宏观和多资产配置观点。",
        organization_name=None,
        creators=("之亦",),
        source_types=("tencent_meeting_recording",),
    ),
)


def get_series_definition(series_id: str) -> SeriesDefinition | None:
    for definition in SERIES_DEFINITIONS:
        if definition.series_id == series_id:
            return definition
    return None


def list_series_definitions() -> list[SeriesDefinition]:
    return list(SERIES_DEFINITIONS)


def classify_item_series(item: dict[str, Any], note_json: dict[str, Any]) -> list[SeriesDefinition]:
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

    if (
        source_type == "zsxq_pdf_document"
        and creator == "Ariston"
        and group_id == "51112284418814"
        and ("WEEKLY WRAP" in title.upper() or "WEEKLY WRAP" in file_name.upper())
    ):
        definition = get_series_definition("weekly_wrap")
        if definition:
            matches.append(definition)

    if source_type == "tencent_meeting_recording" and creator == "之亦":
        title_blob = f"{title}\n{group_name}"
        if "周会" in title_blob:
            definition = get_series_definition("zhiyi_weekly_meeting")
            if definition:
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
        self.root = root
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
            series = classify_item_series(item, note_json)
            updated_note = apply_series_metadata(note_json, series, item)
            changed = updated_note != note_json
            if changed:
                self._write_note(item=item, note_row=note, note_json=updated_note)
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

    def _write_note(self, *, item: dict[str, Any], note_row: dict[str, Any], note_json: dict[str, Any]) -> None:
        now = utc_now_iso()
        self.db.upsert_normalized_note(
            {
                "note_id": note_row["note_id"],
                "item_id": item["item_id"],
                "provider": note_row["provider"],
                "model_name": note_row["model_name"],
                "status": note_row["status"],
                "note_json": note_json,
                "generated_at": note_row["generated_at"],
                "updated_at": now,
                "error_text": note_row.get("error_text"),
            }
        )
        structured_path = self.root / "data" / "items" / str(item["item_id"]) / "normalized" / "structured_note.json"
        write_json(structured_path, note_json)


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


def _dedupe_strings(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result
