from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import build_creator_native, build_source_native, is_ready_item_status, upsert_creator_record
from .media_common import MediaItemPipeline
from .storage import item_paths, sha256_file, stable_id, write_json
from .transcription import Transcriber
from .utils import utc_now_iso

logger = logging.getLogger(__name__)


SUPPORTED_LOCAL_VIDEO_SUFFIXES = frozenset({".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"})


@dataclass(frozen=True)
class LocalVideoUserMeta:
    title: str | None = None
    title_mode: str | None = None
    creator_name: str | None = None
    organization_name: str | None = None
    published_at_iso: str | None = None
    published_at_raw: str | None = None


def is_supported_local_video_path(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_LOCAL_VIDEO_SUFFIXES


class LocalVideoIngestor:
    """Ingest user-provided video files into the normal media pipeline.

    Local videos are copied into the item directory before any extraction. This
    keeps them independent from temporary web-upload paths and lets extract or
    resume rebuild ASR and visual artifacts without the original upload.
    """

    def __init__(self, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.media = MediaItemPipeline(
            root=root,
            paths=paths,
            settings=settings,
            db=db,
            transcriber=Transcriber(settings),
        )

    def add(self, path: Path, *, user_meta: LocalVideoUserMeta | None = None) -> list[dict[str, Any]]:
        source_path = path.expanduser().resolve()
        if not is_supported_local_video_path(source_path):
            raise ValueError(f"unsupported local video path: {source_path}")

        inspection = self._inspect(source_path, user_meta=user_meta)
        existing = self.db.get_item_by_key(inspection["canonical_key"])
        if existing:
            item = self.db.get_item(str(existing["item_id"]))
            if item and is_ready_item_status(item.get("status")):
                logger.info("reusing existing local video item_id=%s path=%s", item["item_id"], source_path)
                return [
                    {
                        "item_id": item["item_id"],
                        "title": item["title"],
                        "status": "skipped",
                        "reason": "already_ingested",
                        "source_url": item["source_url"],
                        "group_key": item["group_key"],
                    }
                ]

        creator_id = self._upsert_creator(inspection)
        return [self._ingest(inspection, creator_id=creator_id, existing=existing)]

    def canonical_key_for_path(self, path: Path) -> str | None:
        source_path = path.expanduser().resolve()
        if not is_supported_local_video_path(source_path):
            return None
        return f"local_video:sha256:{sha256_file(source_path)}"

    def _inspect(self, path: Path, *, user_meta: LocalVideoUserMeta | None) -> dict[str, Any]:
        file_hash = sha256_file(path)
        modified_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        meta = user_meta or LocalVideoUserMeta()
        title_mode = _normalize_title_mode(meta.title_mode)
        filename_title = path.stem
        manual_title = str(meta.title or "").strip()
        title = manual_title if title_mode == "manual" and manual_title else filename_title
        creator_name = str(meta.creator_name or "").strip() or None
        organization_name = str(meta.organization_name or "").strip() or None
        published_at_iso = str(meta.published_at_iso or "").strip() or modified_at.isoformat()
        published_at_raw = str(meta.published_at_raw or "").strip() or modified_at.isoformat()
        source_timezone = _timezone_suffix(published_at_iso) or modified_at.isoformat()[-6:]
        user_meta_payload = {
            "title_mode": title_mode,
            "display_title": manual_title or None,
            "author_name": creator_name,
            "organization_name": organization_name,
        }
        return {
            "source_path": path,
            "canonical_key": f"local_video:sha256:{file_hash}",
            "source_url": str(path),
            "title": title,
            "creator_name": creator_name,
            "published_at_iso": published_at_iso,
            "published_at_raw": published_at_raw,
            "source_timezone": source_timezone,
            "source_native": build_source_native(
                "local_video",
                author_name=creator_name,
                organization_name=organization_name,
                organization_aliases=[organization_name] if organization_name else [],
                user_meta={key: value for key, value in user_meta_payload.items() if value},
                extra={
                    "sha256": file_hash,
                    "original_path": str(path),
                    "filename": path.name,
                    "filename_title": filename_title,
                    "title_mode": title_mode,
                    "uploaded_at": published_at_iso if str(meta.published_at_iso or "").strip() else None,
                },
            ),
        }

    def _upsert_creator(self, inspection: dict[str, Any]) -> str | None:
        creator_name = inspection.get("creator_name")
        if not creator_name:
            return None
        source_native = inspection["source_native"]
        organization_name = source_native.get("organization_name")
        organization_aliases = source_native.get("organization_aliases") or []
        return upsert_creator_record(
            self.db,
            creator_key=f"local_video:creator:{creator_name}",
            source_type="local_video_creator",
            display_name=str(creator_name),
            source_url=None,
            source_native=build_creator_native(
                "local_video",
                display_name=str(creator_name),
                organization_name=str(organization_name) if organization_name else None,
                organization_aliases=organization_aliases,
            ),
        )

    def _ingest(
        self,
        inspection: dict[str, Any],
        *,
        creator_id: str | None,
        existing: dict[str, Any] | None,
    ) -> dict[str, Any]:
        canonical_key = str(inspection["canonical_key"])
        item_id = str(existing["item_id"]) if existing else stable_id("item", canonical_key)
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        now = utc_now_iso()
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "local_video",
                "canonical_key": canonical_key,
                "source_url": inspection["source_url"],
                "title": inspection["title"],
                "creator_id": creator_id,
                "source_published_at": inspection["published_at_iso"],
                "source_published_at_raw": inspection["published_at_raw"],
                "source_timezone": inspection["source_timezone"],
                "ingested_at": existing["ingested_at"] if existing else now,
                "group_key": canonical_key,
                "group_title": inspection["title"],
                "sequence_no": 1,
                "variant_label": None,
                "source_native": inspection["source_native"],
                "status": existing["status"] if existing else "pending",
                "updated_at": now,
            }
        )
        item = self.db.get_item(item_id)
        if not item:
            raise RuntimeError(f"failed to create local video item: {item_id}")

        run_id = stable_id("run", f"{item_id}:local_video_copy:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item_id,
                "stage": "copy_video",
                "tool_name": "shutil.copy2",
                "tool_version": None,
                "tool_config_json": {"source_path": str(inspection["source_path"])},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            raw_video_path = paths.raw_dir / f"video{Path(inspection['source_path']).suffix.lower()}"
            shutil.copy2(inspection["source_path"], raw_video_path)
            metadata_path = paths.raw_dir / "source_metadata.json"
            write_json(
                metadata_path,
                {
                    "source_type": "local_video",
                    "source_url": inspection["source_url"],
                    "source_native": inspection["source_native"],
                },
            )
            self.media.register_asset(item_id, "raw_video", raw_video_path, {"kind": "video", "source": "local_upload"})
            self.media.register_asset(item_id, "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item_id, "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            self.media.ensure_probe(
                item,
                raw_video_path,
                probe_filename="media_probe.json",
                asset_type="media_probe",
                log_label="local video",
            )
            self.media.ensure_transcript(item, raw_video_path, log_label="local video")
        except Exception as exc:
            self.db.set_item_status(item_id, "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

        refreshed = self.db.get_item(item_id) or item
        return {
            "item_id": item_id,
            "title": refreshed["title"],
            "status": refreshed["status"],
            "source_url": refreshed["source_url"],
            "group_key": refreshed["group_key"],
        }


def _normalize_title_mode(value: str | None) -> str:
    text = str(value or "").strip().lower()
    if text in {"manual", "normalize"}:
        return text
    return "filename"


def _timezone_suffix(value: str) -> str | None:
    text = value.strip()
    if text.endswith("Z"):
        return "+00:00"
    if len(text) >= 6 and text[-6] in {"+", "-"} and text[-3] == ":":
        return text[-6:]
    return None
