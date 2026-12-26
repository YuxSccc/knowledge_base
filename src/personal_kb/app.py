from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlsplit

from .answer import AnswerService
from .bilibili import BilibiliIngestor, is_bilibili_creator_url
from .config import AppPaths, Settings
from .db import Database
from .documents import LocalDocumentIngestor, LocalDocumentUserMeta, is_supported_document_path
from .extract import ExtractionService
from .exporter import Exporter
from .ingest_common import is_ready_item_status, is_skip_reingest_item_status
from .local_video import LocalVideoIngestor, LocalVideoUserMeta, is_supported_local_video_path
from .normalize import NormalizationService
from .retrieval.indexing import IndexService
from .retrieval.search import RetrievalService
from .series import SeriesClassifier
from .storage import item_paths
from .tencent_meeting import MeetingUserMeta, TencentMeetingRecordingIngestor, is_tencent_meeting_curl_recipe
from .utils import utc_now_iso
from .xiaohongshu import XiaohongshuReplayIngestor, is_xiaohongshu_replay_url
from .youtube import YouTubeIngestor, is_youtube_video_url
from .zsxq import ZsxqIngestor, extract_zsxq_group_id, is_zsxq_group_url

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UrlRoute:
    name: str
    matcher: Callable[[str], bool]
    handler: Callable[[str], list[dict[str, object]]]


class KnowledgeBaseApp:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.paths = AppPaths.from_root(self.root)
        self.paths.ensure()
        self.db = Database(self.paths.meta_db)
        self.settings = self._load_settings()
        self.bilibili = BilibiliIngestor(self.root, self.paths, self.settings, self.db)
        self.documents = LocalDocumentIngestor(self.root, self.paths, self.settings, self.db)
        self.local_video = LocalVideoIngestor(self.root, self.paths, self.settings, self.db)
        self.xiaohongshu = XiaohongshuReplayIngestor(self.root, self.paths, self.settings, self.db)
        self.youtube = YouTubeIngestor(self.root, self.paths, self.settings, self.db)
        self.tencent_meeting = TencentMeetingRecordingIngestor(self.root, self.paths, self.settings, self.db)
        self.zsxq = ZsxqIngestor(self.root, self.paths, self.settings, self.db, self.documents)
        self.exporter = Exporter()
        self.normalizer = NormalizationService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        self.extractor = ExtractionService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        self._index_service: IndexService | None = None
        self._retrieval_service: RetrievalService | None = None
        self._answer_service: AnswerService | None = None
        self._url_routes = [
            UrlRoute("bilibili_collection", self._is_bilibili_collection_url, self._add_bilibili_collection),
            UrlRoute("bilibili_space", self._is_bilibili_space_url, self._add_bilibili_space),
            UrlRoute("bilibili_video", self._is_bilibili_video_url, self._add_bilibili_video),
            UrlRoute("youtube_video", is_youtube_video_url, self._add_youtube_video),
            UrlRoute("xiaohongshu_live_replay", is_xiaohongshu_replay_url, self._add_xiaohongshu_replay),
            UrlRoute("zsxq_group", is_zsxq_group_url, self._add_zsxq_group),
        ]

    def reload_settings(self, settings: Settings | None = None) -> Settings:
        self.settings = self._load_settings() if settings is None else settings
        self.bilibili = BilibiliIngestor(self.root, self.paths, self.settings, self.db)
        self.documents = LocalDocumentIngestor(self.root, self.paths, self.settings, self.db)
        self.local_video = LocalVideoIngestor(self.root, self.paths, self.settings, self.db)
        self.xiaohongshu = XiaohongshuReplayIngestor(self.root, self.paths, self.settings, self.db)
        self.youtube = YouTubeIngestor(self.root, self.paths, self.settings, self.db)
        self.tencent_meeting = TencentMeetingRecordingIngestor(self.root, self.paths, self.settings, self.db)
        self.zsxq = ZsxqIngestor(self.root, self.paths, self.settings, self.db, self.documents)
        self.normalizer = NormalizationService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        self.extractor = ExtractionService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        self._index_service = None
        self._retrieval_service = None
        self._answer_service = None
        return self.settings

    def _load_settings(self) -> Settings:
        return self.settings_from_overrides(self.db.list_app_settings())

    def settings_from_overrides(self, overrides: Iterable[dict[str, Any]]) -> Settings:
        values = dict(os.environ)
        for row in overrides:
            key = str(row.get("key") or "").strip()
            value = str(row.get("value") or "")
            if key:
                values[key] = value
        return Settings.from_mapping(self.root, values)

    def check_index_connection(self) -> dict[str, Any]:
        return self.index_service.check_connection()

    def add(self, target: str) -> list[dict[str, object]]:
        if is_tencent_meeting_curl_recipe(target):
            logger.info("dispatching tencent meeting add from curl recipe")
            return self.tencent_meeting.add(target)
        path = self._resolve_existing_local_path(target)
        if path is not None:
            if path.is_dir():
                return self._add_directory(path)
            return self._add_file(path)
        return self.add_url(target)

    def add_local_document(
        self,
        target: str,
        *,
        display_title: str | None = None,
        title_mode: str | None = None,
        organization_name: str | None = None,
        author_name: str | None = None,
        published_at_iso: str | None = None,
        published_at_raw: str | None = None,
    ) -> list[dict[str, object]]:
        path = self._resolve_existing_local_path(target)
        if path is None or path.is_dir():
            raise ValueError(f"target is not a local document file: {target}")
        return self.documents.add(
            path,
            user_meta=LocalDocumentUserMeta(
                title=(display_title or "").strip() or None,
                title_mode=(title_mode or "").strip() or None,
                creator_name=(author_name or "").strip() or None,
                organization_name=(organization_name or "").strip() or None,
                published_at_iso=(published_at_iso or "").strip() or None,
                published_at_raw=(published_at_raw or "").strip() or None,
            ),
        )

    def add_tencent_meeting(
        self,
        target: str,
        *,
        display_title: str | None = None,
        organization_name: str | None = None,
        author_name: str | None = None,
    ) -> list[dict[str, object]]:
        if not is_tencent_meeting_curl_recipe(target):
            raise ValueError("target is not a Tencent Meeting curl recipe")
        return self.tencent_meeting.add(
            target,
            user_meta=MeetingUserMeta(
                display_title=(display_title or "").strip() or None,
                organization_name=(organization_name or "").strip() or None,
                author_name=(author_name or "").strip() or None,
            ),
        )

    def add_local_video(
        self,
        target: str,
        *,
        display_title: str | None = None,
        title_mode: str | None = None,
        organization_name: str | None = None,
        author_name: str | None = None,
        published_at_iso: str | None = None,
        published_at_raw: str | None = None,
    ) -> list[dict[str, object]]:
        path = self._resolve_existing_local_path(target)
        if path is None or path.is_dir() or not is_supported_local_video_path(path):
            raise ValueError(f"target is not a supported local video file: {target}")
        return self.local_video.add(
            path,
            user_meta=LocalVideoUserMeta(
                title=(display_title or "").strip() or None,
                title_mode=(title_mode or "").strip() or None,
                creator_name=(author_name or "").strip() or None,
                organization_name=(organization_name or "").strip() or None,
                published_at_iso=(published_at_iso or "").strip() or None,
                published_at_raw=(published_at_raw or "").strip() or None,
            ),
        )

    def add_url(self, url: str) -> list[dict[str, object]]:
        # A Bilibili URL can gain parts after its first item was saved.
        direct = None if self._is_bilibili_video_url(url) else self.db.get_item_by_source_url(url)
        if direct and (is_ready_item_status(direct.get("status")) or is_skip_reingest_item_status(direct.get("status"))):
            return [
                {
                    "item_id": direct["item_id"],
                    "title": direct["title"],
                    "status": "skipped",
                    "reason": "already_ingested" if is_ready_item_status(direct.get("status")) else "marked_unavailable",
                    "source_url": direct["source_url"],
                    "group_key": direct["group_key"],
                }
            ]

        if is_xiaohongshu_replay_url(url):
            existing = self.xiaohongshu.get_existing_item_for_url(url)
            if existing:
                logger.info("short-circuit existing xiaohongshu replay item_id=%s url=%s", existing["item_id"], url)
                return [
                    {
                        "item_id": existing["item_id"],
                        "title": existing["title"],
                        "status": "skipped",
                        "reason": "already_ingested",
                        "source_url": existing["source_url"],
                        "group_key": existing["group_key"],
                    }
                ]

        for route in self._url_routes:
            if route.matcher(url):
                logger.info("dispatching %s add_url for %s", route.name, url)
                return route.handler(url)
        raise ValueError(f"unsupported source url: {url}")

    def _add_bilibili_space(self, url: str) -> list[dict[str, object]]:
        video_urls = self.bilibili.list_creator_videos(url)
        return self._add_bilibili_video_urls(video_urls)

    def _add_bilibili_collection(self, url: str) -> list[dict[str, object]]:
        video_urls = self.bilibili.list_collection_videos(url)
        return self._add_bilibili_video_urls(video_urls)

    def _add_bilibili_video_urls(self, video_urls: list[str]) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        total = len(video_urls)
        for index, video_url in enumerate(video_urls, start=1):
            logger.info("bulk ingest progress %s/%s url=%s", index, total, video_url)
            try:
                batch_results = self.bilibili.add(video_url)
                results.extend(batch_results)
            except Exception as exc:  # noqa: BLE001
                logger.exception("bulk ingest failed for url=%s", video_url)
                results.append(
                    {
                        "source_url": video_url,
                        "status": "failed",
                        "error": str(exc),
                    }
                )
        return results

    def _add_bilibili_video(self, url: str) -> list[dict[str, object]]:
        return self.bilibili.add(url)

    def _add_youtube_video(self, url: str) -> list[dict[str, object]]:
        return self.youtube.add(url)

    def _add_xiaohongshu_replay(self, url: str) -> list[dict[str, object]]:
        return self.xiaohongshu.add(url)

    def _add_zsxq_group(self, url: str) -> list[dict[str, object]]:
        return self.zsxq.add(url)

    def batch_add(self, file_path: Path) -> list[dict[str, Any]]:
        resolved = file_path.expanduser().resolve()
        lines = resolved.read_text(encoding="utf-8").splitlines()
        results: list[dict[str, Any]] = []
        seen_inputs: set[str] = set()
        base_dir = resolved.parent
        for line_no, raw_line in enumerate(lines, start=1):
            value = raw_line.strip()
            if not value or value.startswith("#"):
                continue
            candidate = self._resolve_batch_value(value, base_dir=base_dir)
            seen_key = candidate if isinstance(candidate, str) else str(candidate)
            if seen_key in seen_inputs:
                results.append(
                    {
                        "line": line_no,
                        "input": value,
                        "status": "skipped",
                        "reason": "duplicate_in_batch",
                    }
                )
                continue
            seen_inputs.add(seen_key)
            try:
                batch_results = self.add(candidate if isinstance(candidate, str) else str(candidate))
                for row in batch_results:
                    results.append({"line": line_no, "input": value, **row})
            except Exception as exc:  # noqa: BLE001
                logger.exception("batch add failed line=%s input=%s", line_no, value)
                results.append({"line": line_no, "input": value, "status": "failed", "error": str(exc)})
        return results

    def login_bilibili(self) -> dict[str, Any]:
        self.bilibili.login()
        return {"status": "logged_in"}

    def list_up_videos(self, space_url: str) -> list[str]:
        return self.bilibili.list_creator_videos(space_url)

    def normalize(
        self, target: str | None = None, *, use_batch: bool = False, collect_only: bool = False,
        normalize_mode: str | None = None,
    ) -> list[dict[str, Any]]:
        if collect_only:
            if target is not None:
                raise ValueError("normalize --collect-only does not support target; it only collects pending batch results")
            return self.normalizer.collect_batch_updates()
        items = self._resolve_items(target)
        if not items and target is not None:
            logger.info("normalize target not ingested yet; adding first target=%s", target)
            self.add(target)
            items = self._resolve_items(target)
        if not items:
            if target is None:
                return []
            raise ValueError(f"no ingested items found for target: {target}")
        if normalize_mode is not None:
            self.db.set_normalize_mode((str(item["item_id"]) for item in items), normalize_mode)
            items = [dict(item, normalize_mode=normalize_mode) for item in items]
        ready_items, skipped_items = self._split_normalize_ready_items(items)
        for item in ready_items:
            self._ensure_export_assets(item)
        results = self.normalizer.normalize_items(ready_items, use_batch=use_batch)
        if target is not None:
            results.extend(skipped_items)
        return results

    def extract(self, target: str | None = None, *, force: bool = False, visual: bool = True) -> list[dict[str, Any]]:
        items = self._resolve_items(target)
        if not items:
            if target is None:
                return []
            raise ValueError(f"no ingested items found for target: {target}")
        return self.extractor.extract_items(items, force=force, visual=visual)

    def delete_note(
        self, target: str | None = None, *, delete_all: bool = False, allow_multiple: bool = False
    ) -> dict[str, Any]:
        items = self._resolve_delete_items(target, delete_all=delete_all, allow_multiple=allow_multiple)
        return self.delete_resolved_notes(items)

    def delete_resolved_notes(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        item_ids = [str(item["item_id"]) for item in items]
        with self.index_service.index_lock():
            self.index_service.queue_local_index_cleanup(item_ids)
            note_result = self.normalizer.delete_notes(item_ids)
        index_cleanup = self.index_service.delete_items_best_effort(items) if item_ids else None
        return {"notes": note_result, "index_cleanup": index_cleanup}

    def delete_item(
        self, target: str | None = None, *, delete_all: bool = False, allow_multiple: bool = False
    ) -> dict[str, Any]:
        items = self._resolve_delete_items(target, delete_all=delete_all, allow_multiple=allow_multiple)
        result = self.delete_resolved_items(items)
        if result["status"] == "deleted" and target is not None and is_zsxq_group_url(target):
            result["sync_cleanup"] = {"deleted": self.zsxq.delete_sync_state(target)}
        return result

    def delete_resolved_items(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {"status": "deleted", "item_ids": [], "count": 0}
        deleted: list[dict[str, Any]] = []
        removed_dirs: list[str] = []
        errors: list[dict[str, str]] = []
        note_count = 0
        store = self.normalizer.batch_store
        with self.index_service.index_lock():
            for item in items:
                item_id = str(item["item_id"])
                item_dir = item_paths(self.paths, item_id).item_dir
                with store.item_lock(item_id, blocking=True):
                    # Retain the row for retry even if only part of the tree could be removed.
                    try:
                        if _remove_item_directory(item_dir):
                            removed_dirs.append(str(item_dir))
                        store.remove_items([item_id])
                    except OSError as exc:
                        errors.append({"item_id": item_id, "error": str(exc)})
                        continue
                    self.index_service.queue_local_index_cleanup([item_id])
                    has_note = self.db.get_normalized_note(item_id) is not None
                    # Foreign keys cascade to notes, stage runs and assets.
                    if self.db.delete_items([item_id]):
                        deleted.append(item)
                        note_count += int(has_note)
        item_ids = [str(item["item_id"]) for item in deleted]
        index_cleanup = self.index_service.delete_items_best_effort(deleted) if deleted else None
        return {
            "status": "deleted" if not errors else "partial" if deleted else "failed",
            "item_ids": item_ids,
            "count": len(item_ids),
            "errors": errors,
            "note_cleanup": {"status": "deleted", "item_ids": item_ids, "count": note_count},
            "removed_dirs": removed_dirs,
            "index_cleanup": index_cleanup,
            "sync_cleanup": None,
        }

    def classify_series(self, target: str | None = None) -> list[dict[str, Any]]:
        items = self._resolve_items(target)
        if not items:
            return []
        return SeriesClassifier(root=self.root, db=self.db).classify_items(items)

    def index(
        self,
        target: str | None = None,
        *,
        recreate: bool = False,
        use_batch: bool = False,
        collect_only: bool = False,
    ) -> list[dict[str, Any]]:
        if recreate and target is not None:
            return [{"status": "rejected", "reason": "recreate_requires_full_index", "target": target}]
        if collect_only:
            return self.index_service.index_items_batch([], collect_only=True)
        items = self._resolve_items(target)
        if not items and (target is not None or not self.index_service.pending_index_cleanup()):
            return []
        if use_batch:
            return self.index_service.index_items_batch(items, recreate=recreate)
        attempt_started_at = utc_now_iso()
        try:
            return self.index_service.index_items(items, recreate=recreate)
        except Exception as exc:
            self._mark_unattempted_index_failures(items, attempt_started_at=attempt_started_at, error_text=str(exc))
            raise

    def _mark_unattempted_index_failures(self, items: list[dict[str, Any]], *, attempt_started_at: str, error_text: str) -> None:
        now = utc_now_iso()
        for item in items:
            item_id = str(item.get("item_id") or "")
            if not item_id:
                continue
            note = self.db.get_normalized_note(item_id)
            if not note or note.get("status") != "succeeded":
                continue
            current = self.db.get_item_index_status(item_id)
            if current and str(current.get("updated_at") or "") >= attempt_started_at:
                continue
            self.db.upsert_item_index_status(
                {
                    "item_id": item_id,
                    "backend": "sqlite",
                    "status": "failed",
                    "indexed_at": None,
                    "note_updated_at": note.get("updated_at"),
                    "document_count": 0,
                    "error_text": error_text,
                    "updated_at": now,
                }
            )

    def index_delete(
        self, target: str | None = None, *, delete_all: bool = False, allow_multiple: bool = False
    ) -> dict[str, Any]:
        if delete_all:
            _validate_delete_scope(target, delete_all, allow_multiple)
            return self.index_service.delete_items(delete_all=True)
        items = self._resolve_delete_items(target, delete_all=False, allow_multiple=allow_multiple)
        # Older releases could delete the local row before recording index cleanup.
        if not items and target is not None and target.startswith("item_"):
            known_targets = self.db.index_targets_for_item(target)
            if not known_targets or self.index_service.cleanup_target in known_targets:
                items = [{"item_id": target}]
        return self.index_service.delete_items(items, delete_all=False)

    def retrieve(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        return self.retrieval_service.retrieve(query, limit=limit)

    def ask(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        return self.answer_service.answer(query, limit=limit)

    def export(self, target: str, *, output_dir: Path, export_format: str) -> list[str]:
        items = self._resolve_items(target)
        if not items:
            raise ValueError(f"no ingested items found for target: {target}")
        for item in items:
            self._ensure_export_assets(item)
        return self.exporter.export_items(
            items,
            root=self.root,
            output_dir=output_dir,
            export_format=export_format,
        )

    def _ensure_export_assets(self, item: dict[str, Any]) -> None:
        paths = item_paths(self.paths, str(item["item_id"]))
        transcript_json_path = paths.extracted_dir / "transcript.json"
        if not transcript_json_path.exists():
            return
        if item.get("source_type") == "bilibili_video":
            self.bilibili.media.ensure_rendered_transcript_files(item, transcript_json_path)
        elif item.get("source_type") == "xiaohongshu_live_replay":
            self.xiaohongshu.media.ensure_rendered_transcript_files(item, transcript_json_path)
        elif item.get("source_type") == "tencent_meeting_recording":
            self.tencent_meeting.media.ensure_rendered_transcript_files(item, transcript_json_path)
        elif item.get("source_type") == "local_video":
            self.local_video.media.ensure_rendered_transcript_files(item, transcript_json_path)

    def _resolve_delete_items(
        self, target: str | None, *, delete_all: bool, allow_multiple: bool
    ) -> list[dict[str, Any]]:
        _validate_delete_scope(target, delete_all, allow_multiple)
        if target is None:
            return self.db.list_items()
        # A local path or creator can have the same name as an item ID.
        item = self.db.get_item(target)
        if item or target.startswith("item_"):
            return [item] if item else []
        if self._is_bilibili_video_url(target):
            parts = parse_qs(urlsplit(target).query, keep_blank_values=True).get("p")
            if parts is not None and (len(parts) != 1 or not re.fullmatch(r"[1-9][0-9]*", parts[0])):
                raise ValueError("expected one positive Bilibili part number in ?p=")
            items = self._resolve_bilibili_parts(target, part=int(parts[0]) if parts else None)
        else:
            items = self._resolve_items(target)
        unique = {row["item_id"]: row for row in items}
        if len(unique) > 1 and not allow_multiple:
            raise ValueError(f"target matched {len(unique)} items. Specify an item ID or confirm with --multiple")
        return list(unique.values())

    def _resolve_bilibili_parts(self, target: str, *, part: int | None = None) -> list[dict[str, Any]]:
        inspection = self.bilibili.inspect(target)
        items = []
        for page, _, _ in self.bilibili._select_kept_pages(inspection):
            if part is not None and page.page != part:
                continue
            record = self.db.get_item_by_key(self.bilibili._canonical_item_key(inspection, page))
            if record and (item := self.db.get_item(record["item_id"])):
                items.append(item)
        return items

    def _resolve_items(self, target: str | None) -> list[dict[str, Any]]:
        if target is None:
            return self.db.list_items()

        path = self._resolve_existing_local_path(target)
        if path is not None:
            if path.is_dir():
                items: list[dict[str, Any]] = []
                for candidate in sorted(path.rglob("*")):
                    if not (is_supported_document_path(candidate) or is_supported_local_video_path(candidate)):
                        continue
                    canonical_key = (
                        self.documents.canonical_key_for_path(candidate)
                        if is_supported_document_path(candidate)
                        else self.local_video.canonical_key_for_path(candidate)
                    )
                    if not canonical_key:
                        continue
                    record = self.db.get_item_by_key(canonical_key)
                    if not record:
                        continue
                    item = self.db.get_item(record["item_id"])
                    if item:
                        items.append(item)
                return items
            canonical_key = (
                self.documents.canonical_key_for_path(path)
                if is_supported_document_path(path)
                else self.local_video.canonical_key_for_path(path)
                if is_supported_local_video_path(path)
                else None
            )
            if canonical_key:
                record = self.db.get_item_by_key(canonical_key)
                if record:
                    item = self.db.get_item(record["item_id"])
                    return [item] if item else []

        if target.startswith("item_"):
            item = self.db.get_item(target)
            return [item] if item else []

        tencent_meeting_id = self._extract_tencent_meeting_recording_id(target)
        if tencent_meeting_id:
            return self.db.list_tencent_meeting_items_by_recording_id(tencent_meeting_id)

        if is_tencent_meeting_curl_recipe(target):
            canonical_key = self.tencent_meeting.recipe_to_canonical_key(target)
            record = self.db.get_item_by_key(canonical_key)
            if record:
                item = self.db.get_item(record["item_id"])
                return [item] if item else []
            return []

        if self._is_bilibili_space_url(target):
            creator = self.db.get_creator_by_source_url(target)
            if not creator:
                return []
            return self.db.list_items_by_creator_id(creator["creator_id"])

        if is_zsxq_group_url(target):
            return self.db.list_zsxq_items_by_group_id(extract_zsxq_group_id(target))

        if self._is_bilibili_video_url(target):
            return self._resolve_bilibili_parts(target)

        if is_youtube_video_url(target):
            inspection = self.youtube.inspect(target)
            record = self.db.get_item_by_key(self.youtube._canonical_item_key(inspection))
            if not record:
                return []
            item = self.db.get_item(record["item_id"])
            return [item] if item else []

        if is_xiaohongshu_replay_url(target):
            direct = self.db.get_item_by_source_url(target)
            if direct:
                return [direct]
            inspection = self.xiaohongshu.inspect(target)
            record = self.db.get_item_by_key(self.xiaohongshu._canonical_item_key(inspection))
            if not record:
                return []
            item = self.db.get_item(record["item_id"])
            return [item] if item else []

        creator = self.db.get_creator_by_name(target)
        if creator:
            return self.db.list_items_by_creator_id(creator["creator_id"])

        item = self.db.get_item(target)
        return [item] if item else []

    def _split_normalize_ready_items(self, items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ready: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for item in items:
            if is_ready_item_status(item.get("status")):
                ready.append(item)
                continue
            skipped.append(
                {
                    "item_id": item.get("item_id"),
                    "status": "skipped",
                    "reason": "item_not_ready",
                    "item_status": item.get("status"),
                }
            )
        return ready, skipped

    def _is_bilibili_space_url(self, url: str) -> bool:
        return is_bilibili_creator_url(url)

    def _is_bilibili_collection_url(self, url: str) -> bool:
        return self.bilibili.parse_collection_identity(url) is not None

    def _is_bilibili_video_url(self, url: str) -> bool:
        return "bilibili.com/video/" in url or "bilibili.com/cheese/play/" in url or "b23.tv/" in url

    @property
    def index_service(self) -> IndexService:
        if self._index_service is None:
            self._index_service = IndexService(paths=self.paths, settings=self.settings, db=self.db)
        return self._index_service

    @property
    def retrieval_service(self) -> RetrievalService:
        if self._retrieval_service is None:
            self._retrieval_service = RetrievalService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        return self._retrieval_service

    @property
    def answer_service(self) -> AnswerService:
        if self._answer_service is None:
            self._answer_service = AnswerService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        return self._answer_service

    def _resolve_existing_local_path(self, target: str) -> Path | None:
        candidate = Path(target).expanduser()
        if not candidate.is_absolute():
            candidate = (self.root / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if candidate.exists():
            return candidate
        return None

    def _resolve_batch_value(self, value: str, *, base_dir: Path) -> str | Path:
        if "://" in value:
            return value
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = (base_dir / candidate).resolve()
        else:
            candidate = candidate.resolve()
        return candidate if candidate.exists() else value

    def _extract_tencent_meeting_recording_id(self, target: str) -> str | None:
        match = re.fullmatch(r"tm:(\d+)", target.strip(), re.IGNORECASE)
        if not match:
            return None
        return match.group(1)

    def _add_directory(self, path: Path) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        for candidate in sorted(path.rglob("*")):
            if not candidate.is_file():
                continue
            if not (is_supported_document_path(candidate) or is_supported_local_video_path(candidate)):
                continue
            for row in self._add_file(candidate):
                results.append({"input": str(candidate), **row})
        return results

    def _add_file(self, path: Path) -> list[dict[str, object]]:
        if is_supported_document_path(path):
            logger.info("dispatching local document add for %s", path)
            return self.documents.add(path)
        if is_supported_local_video_path(path):
            logger.info("dispatching local video add for %s", path)
            return self.local_video.add(path)
        raise ValueError(f"unsupported local file: {path}")


def _remove_item_directory(path: Path) -> bool:
    # Only a missing root is safe to treat as a completed earlier attempt.
    # Path.exists() can also return False for inaccessible directories.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    shutil.rmtree(path)
    return True


def _validate_delete_scope(target: str | None, delete_all: bool, allow_multiple: bool) -> None:
    if target is None and delete_all and not allow_multiple:
        return
    if target is not None and target.strip() and not delete_all:
        return
    raise ValueError("specify exactly one non-empty target or --all")
