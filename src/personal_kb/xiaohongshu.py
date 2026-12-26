from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import build_creator_native, build_source_native, is_ready_item_status, upsert_creator_record
from .media_common import MediaItemPipeline
from .storage import item_paths, stable_id, write_json
from .transcription import Transcriber
from .utils import run_command, tmpdir, utc_now_iso

logger = logging.getLogger(__name__)

REPLAY_URL_PATTERN = re.compile(r"(?:www\.)?xiaohongshu\.com/.*/live_replay/", re.IGNORECASE)
DEFAULT_TOOL_REPO = "git@github.com:YuxSccc/xhs_replay_downloader.git"


@dataclass
class ReplayInspection:
    source_url: str
    replay_page_url: str
    replay_id: str
    title: str
    creator_name: str | None
    video_url: str
    api_url: str | None
    room_start_time: int
    published_at_raw: str
    published_at_iso: str
    source_timezone: str | None
    fetch_payload: dict[str, Any]


def is_xiaohongshu_replay_url(url: str) -> bool:
    return bool(REPLAY_URL_PATTERN.search(url))


class XiaohongshuReplayIngestor:
    def __init__(self, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.transcriber = Transcriber(settings)
        self.media = MediaItemPipeline(
            root=root,
            paths=paths,
            settings=settings,
            db=db,
            transcriber=self.transcriber,
        )

    def add(self, url: str) -> list[dict[str, Any]]:
        logger.info("ingesting xiaohongshu replay url=%s", url)
        existing = self.get_existing_item_for_url(url)
        if existing:
            logger.info("reusing existing xiaohongshu replay item_id=%s url=%s", existing["item_id"], url)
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
        inspection = self.inspect(url)
        creator_id = self._upsert_creator(inspection)
        result = self._ingest_replay(inspection, creator_id)
        return [result]

    def get_existing_item_for_url(self, url: str) -> dict[str, Any] | None:
        if not is_xiaohongshu_replay_url(url):
            return None
        record = self.db.get_item_by_key(f"xiaohongshu:replay:{self._extract_replay_id(url)}")
        if not record:
            return None
        item = self.db.get_item(record["item_id"])
        if not item:
            return None
        if is_ready_item_status(item.get("status")):
            return item
        return None

    def retry_download(self, item: dict[str, Any]) -> None:
        inspection = self.inspect(item["source_url"])
        if self._canonical_item_key(inspection) != item["canonical_key"]:
            raise ValueError("Xiaohongshu replay ID changed. Check the original replay link.")
        self._ensure_replay_downloaded(item, inspection, self._source_native(inspection))

    def inspect(self, url: str) -> ReplayInspection:
        if not is_xiaohongshu_replay_url(url):
            raise ValueError(f"unsupported xiaohongshu replay url: {url}")
        payload = self._run_downloader("fetch", url)
        title = str(payload.get("title") or "").strip()
        video_url = str(payload.get("video_url") or "").strip()
        replay_page_url = str(payload.get("replay_page_url") or url).strip() or url
        creator_name = str(payload.get("host_nickname") or "").strip() or None
        room_start_time = self._parse_room_start_time(payload.get("room_start_time"))
        if not title or not video_url or room_start_time is None:
            raise RuntimeError(f"unexpected xiaohongshu fetch payload: {payload}")
        published_dt = self._from_timestamp(room_start_time)
        return ReplayInspection(
            source_url=url,
            replay_page_url=self._canonical_page_url(replay_page_url),
            replay_id=self._extract_replay_id(url),
            title=title,
            creator_name=creator_name,
            video_url=video_url,
            api_url=str(payload.get("api_url") or "").strip() or None,
            room_start_time=room_start_time,
            published_at_raw=published_dt.isoformat(sep=" ", timespec="seconds"),
            published_at_iso=published_dt.isoformat(),
            source_timezone=published_dt.isoformat()[-6:],
            fetch_payload=payload,
        )

    def _ingest_replay(self, inspection: ReplayInspection, creator_id: str | None) -> dict[str, Any]:
        canonical_key = self._canonical_item_key(inspection)
        existing = self.db.get_item_by_key(canonical_key)
        item_id = existing["item_id"] if existing else stable_id("item", canonical_key)
        item_dir = item_paths(self.paths, item_id)
        item_dir.ensure()
        now = utc_now_iso()
        source_native = self._source_native(inspection)
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "xiaohongshu_live_replay",
                "canonical_key": canonical_key,
                "source_url": inspection.replay_page_url,
                "title": inspection.title,
                "creator_id": creator_id,
                "source_published_at": inspection.published_at_iso,
                "source_published_at_raw": inspection.published_at_raw,
                "source_timezone": inspection.source_timezone,
                "ingested_at": existing["ingested_at"] if existing else now,
                "group_key": canonical_key,
                "group_title": inspection.title,
                "sequence_no": 1,
                "variant_label": None,
                "source_native": source_native,
                "status": existing["status"] if existing else "pending",
                "updated_at": now,
            }
        )
        item = self.db.get_item(item_id)
        logger.info("prepared xiaohongshu item item_id=%s title=%s", item_id, inspection.title)
        raw_video_path = self._ensure_replay_downloaded(item, inspection, source_native)
        self.media.ensure_probe(
            item,
            raw_video_path,
            probe_filename="media_probe.json",
            asset_type="media_probe",
            log_label="media",
        )
        self.media.ensure_transcript(item, raw_video_path, log_label="xiaohongshu replay")
        refreshed = self.db.get_item(item_id)
        return {
            "item_id": item_id,
            "title": refreshed["title"],
            "status": refreshed["status"],
            "source_url": refreshed["source_url"],
            "group_key": refreshed["group_key"],
        }

    def _run_downloader(self, command: str, url: str, *, output_path: Path | None = None) -> dict[str, Any]:
        script_path = self._resolve_downloader_script()
        args = ["bash", str(script_path), command, url, "--json"]
        if output_path is not None:
            args.extend(["--output", str(output_path)])
        result = run_command(args, cwd=self.root)
        return self._extract_json_object(result.stdout)

    def _upsert_creator(self, inspection: ReplayInspection) -> str | None:
        if not inspection.creator_name:
            return None
        creator_key = f"xiaohongshu:creator:nickname:{inspection.creator_name}"
        return upsert_creator_record(
            self.db,
            creator_key=creator_key,
            source_type="xiaohongshu_creator",
            display_name=inspection.creator_name,
            source_url=None,
            source_native=build_creator_native(
                "xiaohongshu",
                display_name=inspection.creator_name,
                extra={"host_nickname": inspection.creator_name},
            ),
        )

    def _ensure_replay_downloaded(
        self,
        item: dict[str, Any],
        inspection: ReplayInspection,
        source_native: dict[str, Any],
    ) -> Path:
        raw_assets = self.db.get_assets(item["item_id"], "raw_video")
        if raw_assets:
            path = self.root / raw_assets[0]["rel_path"]
            if path.is_file():
                logger.info("reusing raw replay video item_id=%s path=%s", item["item_id"], path)
                return path

        logger.info("downloading xiaohongshu replay item_id=%s", item["item_id"])
        run_id = stable_id("run", f"{item['item_id']}:download:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "download",
                "tool_name": "xhs-live-replay.sh",
                "tool_version": None,
                "tool_config_json": {"source_url": inspection.source_url},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            with tmpdir() as temp_root:
                bundle_dir = Path(temp_root) / "bundle"
                payload = self._run_downloader("download", inspection.source_url, output_path=bundle_dir)
                source_output = Path(str(payload.get("output_path") or ""))
                source_meta = Path(str(payload.get("meta_path") or ""))
                if not source_output.exists():
                    raise RuntimeError(f"xiaohongshu downloader did not produce a video file: {payload}")
                destination = item_paths(self.paths, item["item_id"]).raw_dir / f"video{source_output.suffix.lower() or '.mp4'}"
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source_output), str(destination))
                downloader_meta_target = item_paths(self.paths, item["item_id"]).raw_dir / "downloader_meta.json"
                if source_meta.exists():
                    shutil.move(str(source_meta), str(downloader_meta_target))
                else:
                    write_json(downloader_meta_target, payload)

            metadata_path = item_paths(self.paths, item["item_id"]).raw_dir / "source_metadata.json"
            source_metadata = {
                "source_type": "xiaohongshu_live_replay",
                "source_url": item["source_url"],
                "inspection": inspection.fetch_payload,
                "source_native": source_native,
            }
            write_json(metadata_path, source_metadata)
            self.media.register_asset(item["item_id"], "raw_video", destination, {"kind": "video"})
            self.media.register_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.media.register_asset(
                item["item_id"],
                "downloader_metadata",
                item_paths(self.paths, item["item_id"]).raw_dir / "downloader_meta.json",
                {"kind": "downloader_metadata"},
            )
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("downloaded xiaohongshu replay item_id=%s path=%s", item["item_id"], destination)
            return destination
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _source_native(self, inspection: ReplayInspection) -> dict[str, Any]:
        return build_source_native(
            "xiaohongshu",
            author_name=inspection.creator_name,
            extra={
                "replay_id": inspection.replay_id,
                "replay_page_url": inspection.replay_page_url,
                "video_url": inspection.video_url,
                "api_url": inspection.api_url,
                "host_nickname": inspection.creator_name,
                "room_start_time": inspection.room_start_time,
            },
        )

    def _canonical_item_key(self, inspection: ReplayInspection) -> str:
        return f"xiaohongshu:replay:{inspection.replay_id}"

    def _extract_json_object(self, text: str) -> dict[str, Any]:
        cleaned = text.strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1:
            raise RuntimeError(f"no JSON object found in xiaohongshu downloader output:\n{text}")
        return json.loads(cleaned[start : end + 1])

    def _parse_room_start_time(self, value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _from_timestamp(self, value: int) -> datetime:
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone()

    def _extract_replay_id(self, url: str) -> str:
        match = re.search(r"/live_replay/([^/?#]+)", url)
        if match:
            return match.group(1)
        parsed = urlparse(url)
        cleaned_path = parsed.path.rstrip("/") or parsed.path
        return cleaned_path or url

    def _canonical_page_url(self, url: str) -> str:
        parsed = urlparse(url)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))

    def _resolve_downloader_script(self) -> Path:
        candidates = [
            self.root / "vendors" / "xhs_replay_downloader" / "xhs-live-replay.sh",
            self.paths.tool_cache_dir / "xhs_replay_downloader" / "xhs-live-replay.sh",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return self._bootstrap_downloader_repo(self.paths.tool_cache_dir / "xhs_replay_downloader")

    def _bootstrap_downloader_repo(self, repo_dir: Path) -> Path:
        logger.info("bootstrapping xiaohongshu replay downloader into %s", repo_dir)
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        if not repo_dir.exists():
            run_command(
                ["git", "clone", DEFAULT_TOOL_REPO, str(repo_dir)],
                cwd=self.root,
            )
        script_path = repo_dir / "xhs-live-replay.sh"
        if not script_path.exists():
            raise FileNotFoundError(f"xiaohongshu replay downloader bootstrap missing script: {script_path}")
        return script_path
