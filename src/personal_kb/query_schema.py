from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any
from zoneinfo import ZoneInfo


QUERY_TIME_ZONE = ZoneInfo("Asia/Shanghai")

ALLOWED_QUERY_MODES = {
    "discover_recent",
    "item_summary",
    "series_slice_summary",
    "topic_summary",
}

ALLOWED_TIME_PRESETS = {
    "recent",
    "yesterday",
    "last_week",
    "this_week",
    "this_month",
    "latest",
    "custom",
}

ALLOWED_FOCUS_TYPES = {
    "overview",
    "viewpoint",
    "prediction",
    "watch",
    "method",
    "knowledge",
    "risk",
    "fact",
}

ALLOWED_SORT_FIELDS = {
    "published_at",
    "relevance",
}

ALLOWED_SORT_ORDERS = {
    "asc",
    "desc",
}


@dataclass(frozen=True)
class SortClause:
    field: str
    order: str

    def __post_init__(self) -> None:
        if self.field not in ALLOWED_SORT_FIELDS:
            raise ValueError(f"unsupported sort field: {self.field}")
        if self.order not in ALLOWED_SORT_ORDERS:
            raise ValueError(f"unsupported sort order: {self.order}")

    def to_dict(self) -> dict[str, str]:
        return {"field": self.field, "order": self.order}


@dataclass(frozen=True)
class TimeRange:
    preset: str | None = None
    gte: str | None = None
    lte: str | None = None

    def __post_init__(self) -> None:
        if self.preset is not None and self.preset not in ALLOWED_TIME_PRESETS:
            raise ValueError(f"unsupported time_range.preset: {self.preset}")

    def to_dict(self) -> dict[str, str | None]:
        return {"preset": self.preset, "gte": self.gte, "lte": self.lte}


@dataclass(frozen=True)
class CanonicalQuery:
    mode: str
    creators: list[str] = field(default_factory=list)
    organizations: list[str] = field(default_factory=list)
    time_range: TimeRange = field(default_factory=TimeRange)
    source_types: list[str] = field(default_factory=list)
    series: list[str] = field(default_factory=list)
    primary_topics: list[str] = field(default_factory=list)
    secondary_topics: list[str] = field(default_factory=list)
    intent_terms: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    focus_types: list[str] = field(default_factory=list)
    sort: list[SortClause] = field(default_factory=lambda: [SortClause(field="relevance", order="desc")])
    limit_items: int | None = None

    def __post_init__(self) -> None:
        if self.mode not in ALLOWED_QUERY_MODES:
            raise ValueError(f"unsupported mode: {self.mode}")
        for focus_type in self.focus_types:
            if focus_type not in ALLOWED_FOCUS_TYPES:
                raise ValueError(f"unsupported focus type: {focus_type}")
        if self.limit_items is not None and self.limit_items <= 0:
            raise ValueError("limit_items must be positive when provided")

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["time_range"] = self.time_range.to_dict()
        payload["sort"] = [clause.to_dict() for clause in self.sort]
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "CanonicalQuery":
        if not isinstance(payload, dict):
            raise TypeError("query payload must be a dict")
        time_range_payload = payload.get("time_range") or {}
        if not isinstance(time_range_payload, dict):
            raise TypeError("time_range must be a dict")
        sort_payload = payload.get("sort") or []
        if not isinstance(sort_payload, list):
            raise TypeError("sort must be a list")
        sort_clauses: list[SortClause] = []
        for item in sort_payload:
            if not isinstance(item, dict):
                raise TypeError("sort items must be objects with field/order")
            sort_clauses.append(SortClause(field=str(item["field"]).strip(), order=str(item["order"]).strip()))
        primary_topics = _string_list(payload.get("primary_topics"))
        secondary_topics = _string_list(payload.get("secondary_topics"))
        intent_terms = _string_list(payload.get("intent_terms"))
        legacy_topics = _string_list(payload.get("topics"))
        if not primary_topics and not secondary_topics and not intent_terms and legacy_topics:
            primary_topics = legacy_topics
        topics = legacy_topics or _merge_unique([primary_topics, secondary_topics, intent_terms])
        return cls(
            mode=str(payload.get("mode") or "").strip(),
            creators=_string_list(payload.get("creators")),
            organizations=_string_list(payload.get("organizations")),
            time_range=TimeRange(
                preset=_optional_string(time_range_payload.get("preset")),
                gte=_optional_string(time_range_payload.get("gte")),
                lte=_optional_string(time_range_payload.get("lte")),
            ),
            source_types=_string_list(payload.get("source_types")),
            series=_string_list(payload.get("series")),
            primary_topics=primary_topics,
            secondary_topics=secondary_topics,
            intent_terms=intent_terms,
            topics=topics,
            focus_types=_string_list(payload.get("focus_types")),
            sort=sort_clauses,
            limit_items=_optional_positive_int(payload.get("limit_items")),
        )


@dataclass(frozen=True)
class CreatorCatalogEntry:
    display_name: str
    aliases: list[str] = field(default_factory=list)
    source_types: list[str] = field(default_factory=list)
    organization_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "display_name": self.display_name,
            "aliases": list(self.aliases),
            "source_types": list(self.source_types),
        }
        if self.organization_name:
            payload["organization_name"] = self.organization_name
        return payload


@dataclass(frozen=True)
class SeriesCatalogEntry:
    series_id: str
    name: str
    creators: list[str] = field(default_factory=list)
    source_types: list[str] = field(default_factory=list)
    organization_name: str | None = None
    description: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "id": self.series_id,
            "name": self.name,
            "creators": list(self.creators),
            "source_types": list(self.source_types),
        }
        if self.organization_name:
            payload["organization_name"] = self.organization_name
        if self.description:
            payload["description"] = self.description
        return payload


@dataclass(frozen=True)
class QueryParserCatalog:
    creators_catalog: list[CreatorCatalogEntry] = field(default_factory=list)
    series_catalog: list[SeriesCatalogEntry] = field(default_factory=list)
    organization_catalog: list[str] = field(default_factory=list)
    source_type_catalog: list[str] = field(default_factory=list)
    focus_type_catalog: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "creators_catalog": [entry.to_dict() for entry in self.creators_catalog],
            "series_catalog": [entry.to_dict() for entry in self.series_catalog],
            "organization_catalog": list(self.organization_catalog),
            "source_type_catalog": list(self.source_type_catalog),
            "focus_type_catalog": list(self.focus_type_catalog),
        }


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _merge_unique(groups: list[list[str]]) -> list[str]:
    result: list[str] = []
    for group in groups:
        for item in group:
            if item and item not in result:
                result.append(item)
    return result


def _optional_string(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _optional_positive_int(value: Any) -> int | None:
    if value is None:
        return None
    parsed = int(value)
    if parsed <= 0:
        raise ValueError("integer value must be positive")
    return parsed
