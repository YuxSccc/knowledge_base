from __future__ import annotations

import mimetypes
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from .storage import rel_path, sha256_file, stable_id
from .utils import utc_now_iso

READY_ITEM_STATUSES = frozenset({"downloaded", "extracted", "normalized", "transcribed"})
SKIP_REINGEST_ITEM_STATUSES = frozenset({"unavailable", "ignored"})

_cancel_check: ContextVar[Callable[[], bool] | None] = ContextVar("ingest_cancel_check", default=None)


@contextmanager
def ingest_cancellation(check: Callable[[], bool]) -> Iterator[None]:
    """Scope cancellation to this job's nested imports, leaving other users of the same KB alone."""
    token = _cancel_check.set(check)
    try:
        yield
    finally:
        _cancel_check.reset(token)


def ingestion_canceled() -> bool:
    check = _cancel_check.get()
    return check is not None and check()


def is_ready_item_status(status: Any) -> bool:
    return str(status or "") in READY_ITEM_STATUSES


def is_skip_reingest_item_status(status: Any) -> bool:
    return str(status or "") in SKIP_REINGEST_ITEM_STATUSES


def compact_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized = compact_metadata(item)
            if normalized is None:
                continue
            if normalized == "":
                continue
            if normalized == []:
                continue
            if normalized == {}:
                continue
            compacted[key] = normalized
        return compacted
    if isinstance(value, list):
        compacted_list = [compact_metadata(item) for item in value]
        return [item for item in compacted_list if item not in (None, "", [], {})]
    if isinstance(value, tuple):
        return compact_metadata(list(value))
    return value


def dedupe_strings(values: list[str] | tuple[str, ...] | None) -> list[str]:
    if not values:
        return []
    deduped: list[str] = []
    for raw in values:
        value = str(raw or "").strip()
        if value and value not in deduped:
            deduped.append(value)
    return deduped


def build_source_native(
    platform: str,
    *,
    author_name: str | None = None,
    organization_name: str | None = None,
    organization_aliases: list[str] | tuple[str, ...] | None = None,
    user_meta: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return compact_metadata(
        {
            "platform": platform,
            "author_name": author_name,
            "organization_name": organization_name,
            "organization_aliases": dedupe_strings(organization_aliases),
            "user_meta": user_meta or {},
            **(extra or {}),
        }
    )


def build_creator_native(
    platform: str,
    *,
    display_name: str,
    aliases: list[str] | tuple[str, ...] | None = None,
    organization_name: str | None = None,
    organization_aliases: list[str] | tuple[str, ...] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    creator_aliases = dedupe_strings([display_name, *(aliases or [])])
    return compact_metadata(
        {
            "platform": platform,
            "display_name": display_name,
            "aliases": creator_aliases,
            "organization_name": organization_name,
            "organization_aliases": dedupe_strings(organization_aliases),
            **(extra or {}),
        }
    )


def upsert_creator_record(
    db: Any,
    *,
    creator_key: str,
    source_type: str,
    display_name: str,
    source_url: str | None,
    source_native: dict[str, Any],
) -> str:
    existing = db.get_creator_by_key(creator_key)
    creator_id = existing["creator_id"] if existing else stable_id("creator", creator_key)
    now = utc_now_iso()
    db.upsert_creator(
        {
            "creator_id": creator_id,
            "source_type": source_type,
            "canonical_key": creator_key,
            "display_name": display_name,
            "source_url": source_url,
            "source_native": source_native,
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
    )
    return creator_id


def register_file_asset(
    db: Any,
    *,
    root: Path,
    item_id: str,
    asset_type: str,
    path: Path,
    metadata_json: dict[str, Any],
    asset_id_length: int = 16,
    published_path: Path | None = None,
) -> None:
    mime_type = mimetypes.guess_type(path.name)[0]
    db.upsert_asset(
        {
            "asset_id": stable_id("asset", f"{item_id}:{asset_type}:{path.name}", length=asset_id_length),
            "item_id": item_id,
            "asset_type": asset_type,
            "rel_path": rel_path(root, published_path or path),
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
            "mime_type": mime_type,
            "metadata_json": metadata_json,
            "created_at": utc_now_iso(),
        }
    )
