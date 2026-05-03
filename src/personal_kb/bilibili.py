from __future__ import annotations

import json
import logging
import platform
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import build_creator_native, build_source_native, is_skip_reingest_item_status, upsert_creator_record
from .media_common import MediaItemPipeline
from .storage import item_paths, stable_id, write_json
from .transcription import Transcriber
from .utils import parse_duration_to_seconds, run_command, tmpdir, utc_now_iso

VARIANT_PATTERNS = [
    ("danmaku", "弹幕版"),
    ("clean", "纯享版"),
    ("subtitle", "字幕版"),
    ("clean", "纯净版"),
    ("clean", "纯净"),
    ("clean", "无弹幕版"),
]

logger = logging.getLogger(__name__)
DEFAULT_BBDOWN_RELEASE_API = "https://api.github.com/repos/nilaoda/BBDown/releases/latest"
VIDEO_EXTENSIONS = (".mp4", ".flv", ".mkv", ".webm", ".avi", ".mov", ".m4s")


@dataclass
class PageInfo:
    page: int
    cid: str | None
    part_title: str
    duration_seconds: int


@dataclass
class VideoInspection:
    source_url: str
    bvid: str | None
    aid: str | None
    title: str
    published_at_raw: str
    published_at_iso: str
    source_timezone: str | None
    up_url: str | None
    creator_name: str | None
    up_mid: str | None
    api_payload: dict[str, Any] | None
    pages: list[PageInfo]
    bbdown_stdout: str


class BilibiliIngestor:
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
        logger.info("ingesting bilibili url=%s", url)
        inspection = self.inspect(url)
        creator_id = self._upsert_creator(inspection)
        kept_pages = self._select_kept_pages(inspection)
        logger.info(
            "selected %s page(s) for ingestion title=%s group_key=%s",
            len(kept_pages),
            inspection.title,
            self._group_key(inspection),
        )
        results: list[dict[str, Any]] = []
        for page_info, variant_label, variant_meta in kept_pages:
            result = self._ingest_page(inspection, creator_id, page_info, variant_label, variant_meta)
            results.append(result)
        return results

    def inspect(self, url: str) -> VideoInspection:
        logger.info("running BBDown inspect for %s", url)
        bbdown = run_command(
            [str(self._bbdown_binary()), "-info", "--show-all", url],
            cwd=self.root,
        )
        info = self._parse_bbdown_info(url, bbdown.stdout)
        logger.info(
            "BBDown inspect parsed title=%s published_at=%s pages=%s",
            info["title"],
            info["published_at_raw"],
            len(info["pages"]),
        )
        api_payload = self._fetch_api_payload(info["bvid"], info["aid"])
        bvid = info["bvid"]
        aid = info["aid"]
        creator_name = None
        up_mid = None
        pages = info["pages"]
        if api_payload:
            api_bvid = api_payload.get("bvid")
            if api_bvid:
                bvid = str(api_bvid)
            api_aid = api_payload.get("aid")
            if api_aid is not None:
                aid = str(api_aid)
            creator_name = api_payload["owner"]["name"]
            up_mid = str(api_payload["owner"]["mid"])
            api_pages = {str(page["cid"]): page for page in api_payload["pages"]}
            merged_pages: list[PageInfo] = []
            for page in pages:
                if page.cid and page.cid in api_pages:
                    api_page = api_pages[page.cid]
                    merged_pages.append(
                        PageInfo(
                            page=page.page,
                            cid=str(api_page["cid"]),
                            part_title=api_page["part"],
                            duration_seconds=int(api_page["duration"]),
                        )
                    )
                else:
                    merged_pages.append(page)
            pages = merged_pages
        published_dt = datetime.strptime(info["published_at_raw"], "%Y-%m-%d %H:%M:%S %z")
        return VideoInspection(
            source_url=url,
            bvid=bvid,
            aid=aid,
            title=info["title"],
            published_at_raw=info["published_at_raw"],
            published_at_iso=published_dt.isoformat(),
            source_timezone=published_dt.isoformat()[-6:],
            up_url=info["up_url"],
            creator_name=creator_name,
            up_mid=up_mid,
            api_payload=api_payload,
            pages=pages,
            bbdown_stdout=bbdown.stdout,
        )

    def list_creator_videos(self, space_url: str) -> list[str]:
        logger.info("listing creator videos for %s", space_url)
        with tmpdir() as temp_root:
            temp_dir = Path(temp_root)
            result = run_command(
                [
                    str(self._bbdown_binary()),
                    "-info",
                    "--work-dir",
                    str(temp_dir),
                    space_url,
                ],
                cwd=self.root,
                check=False,
            )
            txt_files = sorted(temp_dir.glob("*.txt"))
            if not txt_files:
                if result.returncode != 0:
                    logger.warning("BBDown creator listing exited with code=%s", result.returncode)
                raise RuntimeError(f"BBDown did not generate a creator video list under {temp_dir}")
            if result.returncode != 0:
                logger.info(
                    "BBDown creator listing exited with code=%s but generated txt output as expected",
                    result.returncode,
                )
            lines = [
                line.strip()
                for line in txt_files[0].read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        logger.info("listed %s video urls for %s", len(lines), space_url)
        return lines

    def login(self) -> None:
        import subprocess

        bbdown = self._bbdown_binary()
        logger.info("starting BBDown QR login with binary=%s", bbdown)
        completed = subprocess.run([str(bbdown), "login"], cwd=str(self.root))
        if completed.returncode != 0:
            raise RuntimeError(f"BBDown login failed with exit code {completed.returncode}")

    def bbdown_binary_path(self) -> Path:
        return self._bbdown_candidate_path()

    def bbdown_cookie_path(self) -> Path:
        return self._bbdown_candidate_path().parent / "BBDown.data"

    def _bbdown_candidate_path(self) -> Path:
        configured = self.settings.bbdown_path
        if configured:
            return configured
        return self.paths.tool_cache_dir / "bbdown" / "BBDown"

    def _parse_bbdown_info(self, url: str, stdout: str) -> dict[str, Any]:
        aid = None
        title = None
        published_at_raw = None
        up_url = None
        pages: list[PageInfo] = []
        for line in stdout.splitlines():
            line = line.strip()
            if "获取aid结束:" in line:
                aid = line.split("获取aid结束:", 1)[1].strip()
            elif "视频标题:" in line:
                title = line.split("视频标题:", 1)[1].strip()
            elif "发布时间:" in line:
                published_at_raw = line.split("发布时间:", 1)[1].strip()
            elif "UP主页:" in line:
                up_url = line.split("UP主页:", 1)[1].strip()
            else:
                match = re.search(r"P(\d+): \[([^\]]+)\] \[([^\]]+)\] \[([^\]]+)\]", line)
                if match:
                    pages.append(
                        PageInfo(
                            page=int(match.group(1)),
                            cid=match.group(2),
                            part_title=match.group(3),
                            duration_seconds=parse_duration_to_seconds(match.group(4)),
                        )
                    )
        if not title or not published_at_raw:
            raise RuntimeError(f"failed to parse BBDown metadata from output:\n{stdout}")
        bvid_match = re.search(r"(BV[0-9A-Za-z]+)", url)
        bvid = bvid_match.group(1) if bvid_match else None
        return {
            "aid": aid,
            "bvid": bvid,
            "title": title,
            "published_at_raw": published_at_raw,
            "up_url": up_url,
            "pages": pages or [PageInfo(page=1, cid=None, part_title=title, duration_seconds=0)],
        }

    def _fetch_api_payload(self, bvid: str | None, aid: str | None) -> dict[str, Any] | None:
        if not bvid and not aid:
            return None
        if bvid:
            query = f"bvid={bvid}"
        else:
            query = f"aid={aid}"
        req = urllib.request.Request(
            f"https://api.bilibili.com/x/web-interface/view?{query}",
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.bilibili.com",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            logger.warning("failed to fetch bilibili api payload bvid=%s aid=%s", bvid, aid)
            return None
        if payload.get("code") != 0:
            logger.warning("bilibili api returned non-zero code=%s", payload.get("code"))
            return None
        return payload.get("data")

    def _upsert_creator(self, inspection: VideoInspection) -> str | None:
        if not inspection.creator_name and not inspection.up_url:
            return None
        creator_key = f"bilibili:creator:{inspection.up_mid or inspection.up_url}"
        display_name = inspection.creator_name or inspection.up_url.rsplit("/", 1)[-1]
        return upsert_creator_record(
            self.db,
            creator_key=creator_key,
            source_type="bilibili_creator",
            display_name=display_name,
            source_url=inspection.up_url,
            source_native=build_creator_native(
                "bilibili",
                display_name=display_name,
                extra={
                    "up_mid": inspection.up_mid,
                    "up_url": inspection.up_url,
                },
            ),
        )

    def _select_kept_pages(
        self,
        inspection: VideoInspection,
    ) -> list[tuple[PageInfo, str | None, list[dict[str, Any]]]]:
        kept: list[tuple[PageInfo, str | None, list[dict[str, Any]]]] = []
        dedupe_buckets: dict[tuple[str, int | None], int] = {}
        for page in inspection.pages:
            variant_label = self._variant_label(page.part_title)
            if variant_label is None:
                kept.append((page, None, []))
                continue
            dedupe_key = (
                self._variant_content_key(page.part_title, inspection.title),
                self._content_index(page.part_title),
            )
            if dedupe_key not in dedupe_buckets:
                dedupe_buckets[dedupe_key] = len(kept)
                kept.append((page, variant_label, []))
                continue
            kept_index = dedupe_buckets[dedupe_key]
            kept[kept_index][2].append(
                {
                    "page": page.page,
                    "cid": page.cid,
                    "part_title": page.part_title,
                    "duration_seconds": page.duration_seconds,
                    "variant_label": variant_label,
                }
            )
        return kept

    def _ingest_page(
        self,
        inspection: VideoInspection,
        creator_id: str | None,
        page: PageInfo,
        variant_label: str | None,
        variants: list[dict[str, Any]],
    ) -> dict[str, Any]:
        canonical_key = self._canonical_item_key(inspection, page)
        existing = self.db.get_item_by_key(canonical_key)
        item_id = existing["item_id"] if existing else stable_id("item", canonical_key)
        item_dir = item_paths(self.paths, item_id)
        item_dir.ensure()
        now = utc_now_iso()
        title = self._item_title(inspection, page)
        source_native = self._source_native(inspection, page, variants)
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "bilibili_video",
                "canonical_key": canonical_key,
                "source_url": self._part_url(inspection, page),
                "title": title,
                "creator_id": creator_id,
                "source_published_at": inspection.published_at_iso,
                "source_published_at_raw": inspection.published_at_raw,
                "source_timezone": inspection.source_timezone,
                "ingested_at": existing["ingested_at"] if existing else now,
                "group_key": self._group_key(inspection),
                "group_title": inspection.title,
                "sequence_no": page.page,
                "variant_label": variant_label,
                "source_native": source_native,
                "status": existing["status"] if existing else "pending",
                "updated_at": now,
            }
        )
        item = self.db.get_item(item_id)
        if existing and is_skip_reingest_item_status(existing.get("status")):
            logger.info("skipping bilibili unavailable item_id=%s title=%s", item_id, title)
            return {
                "item_id": item_id,
                "title": item["title"],
                "status": "skipped",
                "reason": "marked_unavailable",
                "source_url": item["source_url"],
                "group_key": item["group_key"],
            }
        logger.info("prepared item item_id=%s title=%s", item_id, title)
        raw_video_path = self._ensure_video_downloaded(item, inspection, page, source_native)
        self.media.ensure_probe(
            item,
            raw_video_path,
            probe_filename="media_probe.json",
            asset_type="media_probe",
            log_label="video",
            validator=self._validate_download_duration,
        )
        self.media.ensure_transcript(item, raw_video_path, log_label="bilibili video")
        refreshed = self.db.get_item(item_id)
        return {
            "item_id": item_id,
            "title": refreshed["title"],
            "status": refreshed["status"],
            "source_url": refreshed["source_url"],
            "group_key": refreshed["group_key"],
        }

    def _ensure_video_downloaded(
        self,
        item: dict[str, Any],
        inspection: VideoInspection,
        page: PageInfo,
        source_native: dict[str, Any],
    ) -> Path:
        raw_assets = self.db.get_assets(item["item_id"], "raw_video")
        if raw_assets:
            path = self.root / raw_assets[0]["rel_path"]
            if path.exists():
                logger.info("reusing raw video item_id=%s path=%s", item["item_id"], path)
                return path

        logger.info("downloading video item_id=%s page=%s", item["item_id"], page.page)
        run_id = stable_id("run", f"{item['item_id']}:download_video:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "download",
                "tool_name": "BBDown",
                "tool_version": None,
                "tool_config_json": {"page": page.page, "video": True, "muxed": True},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            with tmpdir() as temp_root:
                temp_dir = Path(temp_root)
                args = [
                    str(self._bbdown_binary()),
                    "--skip-cover",
                    "--skip-subtitle",
                    "--work-dir",
                    str(temp_dir),
                    "--ffmpeg-path",
                    self.settings.ffmpeg_path,
                    "--encoding-priority",
                    "avc,hevc,av1",
                    "-p",
                    str(page.page),
                    inspection.source_url,
                ]
                run_command(args, cwd=self.root)
                downloaded_video = self._find_downloaded_video(temp_dir)
                if not downloaded_video:
                    raise RuntimeError(f"BBDown did not produce a video file under {temp_dir}")
                destination = item_paths(self.paths, item["item_id"]).raw_dir / f"video{downloaded_video.suffix.lower()}"
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(downloaded_video), str(destination))

            metadata_path = item_paths(self.paths, item["item_id"]).raw_dir / "source_metadata.json"
            source_metadata = {
                "source_type": "bilibili_video",
                "source_url": item["source_url"],
                "group_title": inspection.title,
                "bbdown_info_stdout": inspection.bbdown_stdout,
                "bilibili_api_payload": inspection.api_payload,
                "page": {
                    "page": page.page,
                    "cid": page.cid,
                    "part_title": page.part_title,
                    "duration_seconds": page.duration_seconds,
                },
                "source_native": source_native,
            }
            write_json(metadata_path, source_metadata)
            self.media.register_asset(item["item_id"], "raw_video", destination, {"kind": "video", "muxed": True})
            self.media.register_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("downloaded video item_id=%s path=%s", item["item_id"], destination)
            return destination
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _ensure_audio_downloaded(
        self,
        item: dict[str, Any],
        inspection: VideoInspection,
        page: PageInfo,
        source_native: dict[str, Any],
    ) -> Path:
        raw_assets = self.db.get_assets(item["item_id"], "raw_audio")
        if raw_assets:
            path = self.root / raw_assets[0]["rel_path"]
            if path.exists():
                logger.info("reusing raw audio item_id=%s path=%s", item["item_id"], path)
                return path

        logger.info("downloading audio item_id=%s page=%s", item["item_id"], page.page)
        run_id = stable_id("run", f"{item['item_id']}:download:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "download",
                "tool_name": "BBDown",
                "tool_version": None,
                "tool_config_json": {"page": page.page, "audio_only": True},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            with tmpdir() as temp_root:
                temp_dir = Path(temp_root)
                args = [
                    str(self._bbdown_binary()),
                    "--audio-only",
                    "--skip-cover",
                    "--skip-subtitle",
                    "--work-dir",
                    str(temp_dir),
                    "-p",
                    str(page.page),
                    inspection.source_url,
                ]
                run_command(args, cwd=self.root)
                downloaded_audio = self._find_downloaded_audio(temp_dir)
                if not downloaded_audio:
                    raise RuntimeError(f"BBDown did not produce an audio file under {temp_dir}")
                destination = item_paths(self.paths, item["item_id"]).raw_dir / f"audio{downloaded_audio.suffix.lower()}"
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(downloaded_audio), str(destination))

            metadata_path = item_paths(self.paths, item["item_id"]).raw_dir / "source_metadata.json"
            source_metadata = {
                "source_type": "bilibili_video",
                "source_url": item["source_url"],
                "group_title": inspection.title,
                "bbdown_info_stdout": inspection.bbdown_stdout,
                "bilibili_api_payload": inspection.api_payload,
                "page": {
                    "page": page.page,
                    "cid": page.cid,
                    "part_title": page.part_title,
                    "duration_seconds": page.duration_seconds,
                },
                "source_native": source_native,
            }
            write_json(metadata_path, source_metadata)
            self.media.register_asset(item["item_id"], "raw_audio", destination, {"kind": "audio"})
            self.media.register_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("downloaded audio item_id=%s path=%s", item["item_id"], destination)
            return destination
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _validate_download_duration(self, item: dict[str, Any], probe_payload: dict[str, Any]) -> None:
        source_native = item.get("source_native") or {}
        expected_seconds = source_native.get("duration_seconds")
        try:
            expected = float(expected_seconds)
        except (TypeError, ValueError):
            return
        if expected <= 0:
            return
        actual = self._probe_duration_seconds(probe_payload)
        if actual is None:
            return
        tolerance_seconds = max(15.0, expected * 0.02)
        if actual + tolerance_seconds < expected:
            raise RuntimeError(
                "downloaded media appears truncated; expected "
                f"{expected:.1f}s from source metadata but got {actual:.1f}s. "
                "This usually means BBDown is not logged in or the cookie has expired."
            )

    def _probe_duration_seconds(self, probe_payload: dict[str, Any]) -> float | None:
        format_payload = probe_payload.get("format")
        if isinstance(format_payload, dict):
            try:
                value = format_payload.get("duration")
                if value is not None:
                    return float(value)
            except (TypeError, ValueError):
                pass
        streams = probe_payload.get("streams")
        if isinstance(streams, list):
            for stream in streams:
                if not isinstance(stream, dict):
                    continue
                try:
                    value = stream.get("duration")
                    if value is not None:
                        return float(value)
                except (TypeError, ValueError):
                    continue
        return None

    def _canonical_item_key(self, inspection: VideoInspection, page: PageInfo) -> str:
        base = self._video_base_key(inspection.bvid, inspection.aid, inspection.source_url)
        leaf = page.cid or f"p{page.page}"
        return f"bilibili:item:{base}:{leaf}"

    def _group_key(self, inspection: VideoInspection) -> str:
        base = self._video_base_key(inspection.bvid, inspection.aid, inspection.source_url)
        return f"bilibili:group:{base}"

    def _part_url(self, inspection: VideoInspection, page: PageInfo) -> str:
        return self._canonical_source_url(inspection.bvid, inspection.aid, page.page, inspection.source_url)

    def _item_title(self, inspection: VideoInspection, page: PageInfo) -> str:
        if len(inspection.pages) == 1 and page.part_title == inspection.title:
            return inspection.title
        return f"{inspection.title} [P{page.page}] {page.part_title}"

    def _source_native(
        self,
        inspection: VideoInspection,
        page: PageInfo,
        variants: list[dict[str, Any]],
    ) -> dict[str, Any]:
        payload = build_source_native(
            "bilibili",
            author_name=inspection.creator_name,
            extra={
                "bvid": inspection.bvid,
                "aid": inspection.aid,
                "cid": page.cid,
                "page": page.page,
                "part_title": page.part_title,
                "duration_seconds": page.duration_seconds,
                "part_count": len(inspection.pages),
                "up_mid": inspection.up_mid,
                "up_url": inspection.up_url,
            },
        )
        if variants:
            payload["variants"] = variants
        return payload

    def _video_base_key(self, bvid: str | None, aid: str | None, fallback: str) -> str:
        return bvid or aid or fallback

    def _canonical_source_url(
        self,
        bvid: str | None,
        aid: str | None,
        page_no: int,
        fallback: str,
    ) -> str:
        if bvid:
            base = f"https://www.bilibili.com/video/{bvid}"
        elif aid:
            base = f"https://www.bilibili.com/video/av{aid}"
        else:
            base = fallback
        if page_no > 1:
            return f"{base}?p={page_no}"
        return base

    def _bbdown_binary(self) -> Path:
        binary_path = self._bbdown_candidate_path()
        if binary_path.exists():
            return binary_path
        return self._bootstrap_bbdown(binary_path.parent)

    def _bootstrap_bbdown(self, tool_dir: Path) -> Path:
        tool_dir.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(
            DEFAULT_BBDOWN_RELEASE_API,
            headers={"User-Agent": "personal-kb"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.load(response)
        asset = self._select_bbdown_asset(release)
        archive_path = tool_dir / str(asset["name"])
        logger.info("downloading BBDown release asset=%s", asset["browser_download_url"])
        urllib.request.urlretrieve(asset["browser_download_url"], archive_path)
        with zipfile.ZipFile(archive_path) as archive:
            member_name = next(
                (
                    name
                    for name in archive.namelist()
                    if Path(name).name in {"BBDown", "BBDown.exe"}
                ),
                None,
            )
            if member_name is None:
                raise RuntimeError(f"BBDown archive does not contain executable: {archive_path}")
            archive.extract(member_name, path=tool_dir)
            extracted_path = tool_dir / member_name
        binary_path = tool_dir / "BBDown"
        if extracted_path != binary_path:
            binary_path.parent.mkdir(parents=True, exist_ok=True)
            if binary_path.exists():
                binary_path.unlink()
            shutil.move(str(extracted_path), str(binary_path))
            parent_dir = extracted_path.parent
            while parent_dir != tool_dir and parent_dir.exists():
                try:
                    parent_dir.rmdir()
                except OSError:
                    break
                parent_dir = parent_dir.parent
        binary_path.chmod(binary_path.stat().st_mode | 0o111)
        write_json(
            tool_dir / "release.json",
            {
                "tag_name": release.get("tag_name"),
                "asset_name": asset["name"],
                "download_url": asset["browser_download_url"],
            },
        )
        archive_path.unlink(missing_ok=True)
        return binary_path

    def _select_bbdown_asset(self, release: dict[str, Any]) -> dict[str, Any]:
        system = platform.system().lower()
        machine = platform.machine().lower()
        if system == "linux":
            os_name = "linux"
        elif system == "darwin":
            os_name = "osx"
        else:
            raise RuntimeError(f"unsupported platform for automatic BBDown bootstrap: {platform.system()}")

        if machine in {"x86_64", "amd64"}:
            arch = "x64"
        elif machine in {"aarch64", "arm64"}:
            arch = "arm64"
        else:
            raise RuntimeError(f"unsupported architecture for automatic BBDown bootstrap: {platform.machine()}")

        expected_suffix = f"_{os_name}-{arch}.zip"
        for asset in release.get("assets", []):
            name = str(asset.get("name") or "")
            if name.endswith(expected_suffix):
                return asset
        raise RuntimeError(f"no BBDown release asset found for {os_name}-{arch}")

    def _find_downloaded_audio(self, temp_dir: Path) -> Path | None:
        candidates = []
        for extension in (".m4a", ".aac", ".mp3", ".flac", ".wav", ".mp4"):
            candidates.extend(temp_dir.rglob(f"*{extension}"))
        candidates = [path for path in candidates if path.is_file()]
        if not candidates:
            return None
        candidates.sort(key=lambda path: path.stat().st_size, reverse=True)
        return candidates[0]

    def _find_downloaded_video(self, temp_dir: Path) -> Path | None:
        candidates: list[Path] = []
        for extension in VIDEO_EXTENSIONS:
            candidates.extend(temp_dir.rglob(f"*{extension}"))
        candidates = [path for path in candidates if path.is_file() and path.stat().st_size > 0]
        if not candidates:
            return None
        preferred = [path for path in candidates if path.suffix.lower() != ".m4s"]
        pool = preferred or candidates
        pool.sort(key=lambda path: path.stat().st_size, reverse=True)
        return pool[0]

    def _variant_label(self, title: str) -> str | None:
        for label, token in VARIANT_PATTERNS:
            if token in title:
                return label
        return None

    def _variant_content_key(self, part_title: str, group_title: str) -> str:
        text = part_title
        for _, token in VARIANT_PATTERNS:
            text = text.replace(token, "")
        text = re.sub(r"(?i)P\s*\d+", "", text)
        text = re.sub(r"\s+", "", text)
        text = re.sub(r"[【】\[\]\-_（）()]+", "", text)
        if not text:
            return group_title
        return text

    def _content_index(self, part_title: str) -> int | None:
        match = re.search(r"(?i)P\s*(\d+)", part_title)
        if match:
            return int(match.group(1))
        match = re.search(r"第(\d+)[Pp集]", part_title)
        if match:
            return int(match.group(1))
        return None
