from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from .bilibili import BilibiliIngestor
from .config import AppPaths, Settings
from .db import Database
from .exporter import Exporter
from .normalize import NormalizationService
from .query_parser import SearchRequest, parse_search_request_from_ask
from .search import SearchService
from .storage import item_paths

logger = logging.getLogger(__name__)


class KnowledgeBaseApp:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.paths = AppPaths.from_root(self.root)
        self.paths.ensure()
        self.settings = Settings.from_env(self.root)
        self.db = Database(self.paths.meta_db)
        self.bilibili = BilibiliIngestor(self.root, self.paths, self.settings, self.db)
        self.exporter = Exporter()
        self.normalizer = NormalizationService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)
        self.search_service = SearchService(paths=self.paths, settings=self.settings, db=self.db)

    def add_url(self, url: str) -> list[dict[str, object]]:
        if "space.bilibili.com/" in url:
            logger.info("dispatching bulk add for creator space %s", url)
            video_urls = self.bilibili.list_creator_videos(url)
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

        if "bilibili.com/video/" not in url and "b23.tv/" not in url:
            raise ValueError(f"unsupported source url: {url}")
        logger.info("dispatching add_url for %s", url)
        return self.bilibili.add(url)

    def list_up_videos(self, space_url: str) -> list[str]:
        return self.bilibili.list_creator_videos(space_url)

    def normalize(self, target: str | None = None) -> list[dict[str, Any]]:
        items = self._resolve_items(target)
        if not items:
            return []
        for item in items:
            self._ensure_export_assets(item)
        return self.normalizer.normalize_items(items)

    def index(self, target: str | None = None) -> list[dict[str, Any]]:
        items = self._resolve_items(target)
        if not items:
            return []
        return self.search_service.index_items(items)

    def delete_note(self, target: str | None = None) -> dict[str, Any]:
        items = self._resolve_items(target)
        item_ids = [str(item["item_id"]) for item in items]
        note_result = self.normalizer.delete_notes(item_ids)
        index_result = self.search_service.delete_index_stage(item_ids=item_ids, source_stage="normalized")
        return {"notes": note_result, "index": index_result}

    def delete_index(self, target: str | None = None) -> dict[str, Any]:
        items = self._resolve_items(target)
        if target is None:
            return self.search_service.delete_index(item_ids=None)
        return self.search_service.delete_index(item_ids=[str(item["item_id"]) for item in items])

    def search(self, request: SearchRequest) -> dict[str, Any]:
        return self.search_service.search(request, base_now=self._base_now())

    def ask(self, query: str, *, limit: int = 10) -> dict[str, Any]:
        request = parse_search_request_from_ask(
            query,
            creator_records=self.db.list_creators(),
            base_now=self._base_now(),
            limit=limit,
        )
        search_result = self.search(request)
        return {
            "parsed_search": search_result["search"],
            "results": search_result["results"],
        }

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
        if item.get("source_type") != "bilibili_video":
            return
        paths = item_paths(self.paths, str(item["item_id"]))
        transcript_json_path = paths.extracted_dir / "transcript.json"
        if not transcript_json_path.exists():
            return
        self.bilibili._ensure_rendered_transcript_files(
            item,
            transcript_json_path,
            paths.extracted_dir / "transcript.md",
            paths.extracted_dir / "transcript_sparse.md",
            paths.extracted_dir / "transcript.txt",
        )

    def _resolve_items(self, target: str | None) -> list[dict[str, Any]]:
        if target is None:
            return self.db.list_items()

        if target.startswith("item_"):
            item = self.db.get_item(target)
            return [item] if item else []

        if "space.bilibili.com/" in target:
            creator = self.db.get_creator_by_source_url(target)
            if not creator:
                return []
            return self.db.list_items_by_creator_id(creator["creator_id"])

        if "bilibili.com/video/" in target or "b23.tv/" in target:
            inspection = self.bilibili.inspect(target)
            items: list[dict[str, Any]] = []
            for page, _, _ in self.bilibili._select_kept_pages(inspection):
                record = self.db.get_item_by_key(self.bilibili._canonical_item_key(inspection, page))
                if not record:
                    continue
                item = self.db.get_item(record["item_id"])
                if item:
                    items.append(item)
            return items

        creator = self.db.get_creator_by_name(target)
        if creator:
            return self.db.list_items_by_creator_id(creator["creator_id"])

        item = self.db.get_item(target)
        return [item] if item else []

    def _base_now(self) -> datetime:
        return datetime.now().astimezone()
