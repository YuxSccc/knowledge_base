from __future__ import annotations

import json
import logging
import hashlib
import platform
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import (
    build_creator_native,
    build_source_native,
    ingestion_canceled,
    is_ready_item_status,
    is_skip_reingest_item_status,
    upsert_creator_record,
)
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
COLLECTION_ARCHIVES_API = "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list"
COLLECTION_PAGE_SIZE = 30
WBI_MIXIN_KEY_TABLE = (
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
    37,
    48,
    7,
    16,
    24,
    55,
    40,
    61,
    26,
    17,
    0,
    1,
    60,
    51,
    30,
    4,
    22,
    25,
    54,
    21,
    56,
    59,
    6,
    63,
    57,
    62,
    11,
    36,
    20,
    34,
    44,
    52,
)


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


@dataclass
class BilibiliApiResult:
    code: int | None
    message: str | None
    data: dict[str, Any] | None


@dataclass
class VideoAccessPreflight:
    source_url: str
    bvid: str | None
    aid: str | None
    api_payload: dict[str, Any] | None
    api_code: int | None
    api_message: str | None
    skip_reason: str | None
    is_upower_exclusive: bool
    is_upower_play: bool

    @property
    def should_skip(self) -> bool:
        return self.skip_reason is not None


def is_bilibili_creator_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return (
        parsed.hostname in {"space.bilibili.com", "www.space.bilibili.com"}
        and re.fullmatch(r"/\d+(?:/(?:upload/)?video)?/?", parsed.path) is not None
    )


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
        preflight = self.preflight_access(url)
        if preflight and preflight.should_skip:
            logger.info("skipping bilibili video before BBDown url=%s reason=%s", url, preflight.skip_reason)
            return self._mark_skipped_from_preflight(preflight)
        # The access check already lists current parts for most single-part videos.
        # Reuse that list to avoid launching BBDown for each completed season member.
        api_pages = (preflight.api_payload or {}).get("pages") if preflight else None
        if isinstance(api_pages, list) and len(api_pages) == 1 and isinstance(api_pages[0], dict):
            page = self._api_pages(preflight.api_payload)[0]
            key = self._canonical_item_key_from_identity(bvid=preflight.bvid, aid=preflight.aid, source_url=url, page=page)
            cached = self._completed_page_result(self.db.get_item_by_key(key))
            if cached:
                return [cached]
        try:
            inspection = self.inspect(url)
        except RuntimeError as exc:
            if self._is_bbdown_unavailable_error(str(exc)):
                bvid, aid = self._parse_video_identity(url)
                return self._mark_unavailable_from_identity(
                    source_url=url,
                    bvid=bvid,
                    aid=aid,
                    reason="bilibili_bbdown_unavailable",
                    error_text=str(exc),
                )
            raise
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
            if ingestion_canceled():
                break
            try:
                result = self._ingest_page(inspection, creator_id, page_info, variant_label, variant_meta)
            except Exception as exc:  # One unavailable part must not discard its siblings' results.
                logger.exception("Bilibili ingestion failed for %s part %s", url, page_info.page)
                result = {"source_url": self._part_url(inspection, page_info), "status": "failed", "error": str(exc)}
                existing = self.db.get_item_by_key(self._canonical_item_key(inspection, page_info))
                if existing:
                    result["item_id"] = existing["item_id"]
                    self.db.set_item_status(existing["item_id"], "failed", utc_now_iso())
            results.append(result)
        return results

    def retry_download(self, item: dict[str, Any]) -> None:
        """Retry one stored part without expanding the URL or skipping ignored records."""
        url = item["source_url"]
        advice = "Check the video link, BBDown login and access permissions."
        preflight = self.preflight_access(url)
        if preflight and preflight.should_skip:
            raise ValueError(f"{preflight.skip_reason}: {advice}")
        try:
            inspection = self.inspect(url)
            page = self._stored_page(item, inspection)
            variants = (item.get("source_native") or {}).get("variants") or []
            self._ensure_video_downloaded(item, inspection, page, self._source_native(inspection, page, variants))
        except RuntimeError as exc:
            if self._is_bbdown_unavailable_error(str(exc)):
                raise ValueError(f"bilibili_bbdown_unavailable: {advice}") from exc
            raise

    @staticmethod
    def _stored_page(item: dict[str, Any], inspection: VideoInspection) -> PageInfo:
        native = item.get("source_native") or {}
        query = urllib.parse.parse_qs(urllib.parse.urlparse(item["source_url"]).query)
        number = int(item.get("sequence_no") or native.get("page") or query.get("p", ["1"])[0])
        page = next((part for part in inspection.pages if part.page == number), None)
        if page is None or (native.get("cid") and str(native["cid"]) != page.cid):
            raise ValueError(f"Bilibili P{number} is missing or has changed. Check the original video link.")
        return page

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
        url_bvid, url_aid = self._parse_video_identity(url)
        bvid = info["bvid"] or url_bvid
        aid = url_aid or info["aid"]
        api_payload = self._fetch_api_payload(bvid, aid)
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
            owner = api_payload.get("owner") if isinstance(api_payload.get("owner"), dict) else {}
            creator_name = str(owner.get("name") or "") or None
            up_mid = str(owner.get("mid") or "") or None
            if api_payload.get("source_kind") == "bilibili_cheese":
                pages = self._api_pages(api_payload)
            else:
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
        if not is_bilibili_creator_url(space_url):
            raise ValueError(f"unsupported Bilibili creator URL: {space_url}")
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
        lines = self._apply_space_lesson_url_overrides(space_url, lines)
        logger.info("listed %s video urls for %s", len(lines), space_url)
        return lines

    def parse_collection_identity(self, url: str) -> tuple[str, str] | None:
        """Return the creator and season IDs for a Bilibili space collection URL."""
        parsed = urllib.parse.urlparse(url)
        if parsed.hostname not in {"space.bilibili.com", "www.space.bilibili.com"}:
            return None
        match = re.fullmatch(r"/(\d+)/lists/(\d+)/?", parsed.path)
        if not match:
            return None
        query = urllib.parse.parse_qs(parsed.query)
        collection_type = query.get("type", ["season"])[0].lower()
        if collection_type != "season":
            return None
        return match.group(1), match.group(2)

    def list_collection_videos(self, collection_url: str) -> list[str]:
        """List only the video URLs belonging to a Bilibili space collection.

        This intentionally uses Bilibili's collection endpoint instead of BBDown's
        space listing, because BBDown treats collection URLs as creator-space URLs.
        """
        identity = self.parse_collection_identity(collection_url)
        if identity is None:
            raise ValueError(f"unsupported bilibili collection url: {collection_url}")
        mid, season_id = identity
        mixin_key = self._wbi_mixin_key()
        if not mixin_key:
            raise RuntimeError("unable to obtain Bilibili WBI signing key for collection listing")

        video_urls: list[str] = []
        seen_urls: set[str] = set()
        total: int | None = None
        for page_no in range(1, 1_001):
            if ingestion_canceled():
                return video_urls
            api_url = self._wbi_signed_url(
                COLLECTION_ARCHIVES_API,
                {
                    "mid": mid,
                    "season_id": season_id,
                    "page_num": str(page_no),
                    "page_size": str(COLLECTION_PAGE_SIZE),
                    "sort_reverse": "false",
                    "web_location": "333.1387",
                },
                mixin_key=mixin_key,
            )
            if api_url is None:
                raise RuntimeError("unable to sign Bilibili collection listing request")
            try:
                payload = self._fetch_json_api(api_url)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"failed to fetch Bilibili collection listing: {collection_url}") from exc
            result = self._api_result_from_payload(payload)
            if result.code != 0 or result.data is None:
                message = result.message or "unknown API error"
                raise RuntimeError(f"Bilibili collection listing failed (code={result.code}): {message}")

            page = result.data.get("page") if isinstance(result.data.get("page"), dict) else {}
            if total is None:
                try:
                    total = int(page.get("total"))
                except (TypeError, ValueError):
                    total = None
            archives = result.data.get("archives") if isinstance(result.data.get("archives"), list) else []
            for archive in archives:
                if not isinstance(archive, dict):
                    continue
                video_url = self._collection_archive_url(archive)
                if video_url and video_url not in seen_urls:
                    seen_urls.add(video_url)
                    video_urls.append(video_url)

            if total is not None and page_no * COLLECTION_PAGE_SIZE >= total:
                break
            if len(archives) < COLLECTION_PAGE_SIZE:
                break
        else:
            raise RuntimeError(f"Bilibili collection listing exceeded 1000 pages: {collection_url}")

        if not video_urls:
            raise RuntimeError(f"Bilibili collection contains no playable video entries: {collection_url}")
        logger.info(
            "listed %s video url(s) from bilibili collection season_id=%s mid=%s",
            len(video_urls),
            season_id,
            mid,
        )
        return video_urls

    def _collection_archive_url(self, archive: dict[str, Any]) -> str | None:
        bvid = str(archive.get("bvid") or "").strip()
        if bvid:
            return f"https://www.bilibili.com/video/{bvid}"
        aid = archive.get("aid")
        if aid is not None and str(aid).strip():
            return f"https://www.bilibili.com/video/av{aid}"
        return None

    def _apply_space_lesson_url_overrides(self, space_url: str, video_urls: list[str]) -> list[str]:
        overrides = self._space_lesson_url_overrides(space_url, expected_count=len(video_urls))
        if not overrides:
            return video_urls
        result: list[str] = []
        for video_url in video_urls:
            bvid, aid = self._parse_video_identity(video_url)
            result.append(overrides.get(f"bvid:{bvid}") or overrides.get(f"aid:{aid}") or video_url)
        converted = sum(1 for before, after in zip(video_urls, result, strict=True) if before != after)
        if converted:
            logger.info("converted %s bilibili lesson video url(s) to cheese urls for %s", converted, space_url)
        return result

    def _space_lesson_url_overrides(self, space_url: str, *, expected_count: int) -> dict[str, str]:
        mid_match = re.search(r"space\.bilibili\.com/(\d+)", space_url)
        if not mid_match:
            return {}
        mid = mid_match.group(1)
        page_count = max(1, min(20, (expected_count + 29) // 30 + 1))
        overrides: dict[str, str] = {}
        mixin_key = self._wbi_mixin_key()
        for page_no in range(1, page_count + 1):
            if ingestion_canceled():
                break
            api_url = self._wbi_signed_url(
                "https://api.bilibili.com/x/space/wbi/arc/search",
                {
                    "mid": mid,
                    "ps": "30",
                    "pn": str(page_no),
                    "order": "pubdate",
                    "platform": "web",
                },
                mixin_key=mixin_key,
            )
            if api_url is None:
                api_url = (
                    "https://api.bilibili.com/x/space/arc/search"
                    f"?mid={mid}&ps=30&pn={page_no}&order=pubdate&platform=web"
                )
            try:
                payload = self._fetch_json_api(api_url)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                logger.warning("failed to fetch bilibili space archive page mid=%s page=%s", mid, page_no)
                break
            api_result = self._api_result_from_payload(payload)
            if api_result.code != 0:
                logger.warning(
                    "bilibili space archive returned non-zero code=%s mid=%s page=%s",
                    api_result.code,
                    mid,
                    page_no,
                )
                break
            data = api_result.data or {}
            archive_list = data.get("list") if isinstance(data.get("list"), dict) else {}
            videos = archive_list.get("vlist") if isinstance(archive_list.get("vlist"), list) else []
            if not videos:
                break
            for video in videos:
                if not isinstance(video, dict):
                    continue
                if not video.get("is_lesson_video"):
                    continue
                jump_url = self._normalize_bilibili_url(str(video.get("jump_url") or ""))
                if not jump_url or "/cheese/play/ep" not in jump_url:
                    continue
                aid = video.get("aid")
                bvid = video.get("bvid")
                if aid is not None:
                    overrides[f"aid:{aid}"] = jump_url
                if bvid:
                    overrides[f"bvid:{bvid}"] = jump_url
        return overrides

    def _normalize_bilibili_url(self, url: str) -> str | None:
        url = url.strip()
        if not url:
            return None
        if url.startswith("//"):
            return f"https:{url}"
        if url.startswith("/"):
            return f"https://www.bilibili.com{url}"
        return url

    def preflight_access(self, url: str) -> VideoAccessPreflight | None:
        bvid, aid = self._parse_video_identity(url)
        if not bvid and not aid:
            return None
        api_result = self._fetch_api_result(bvid, aid)
        if api_result is None:
            return None
        if api_result.code == -404:
            return VideoAccessPreflight(
                source_url=url,
                bvid=bvid,
                aid=aid,
                api_payload=None,
                api_code=api_result.code,
                api_message=api_result.message,
                skip_reason="bilibili_api_not_found",
                is_upower_exclusive=False,
                is_upower_play=False,
            )
        api_payload = api_result.data
        if not api_payload and api_result.code != -403:
            return None
        api_payload = api_payload or {}
        is_upower_exclusive = bool(api_payload.get("is_upower_exclusive"))
        is_upower_play = bool(api_payload.get("is_upower_play"))
        no_permission = api_result.code == -403 or (is_upower_exclusive and not is_upower_play)
        return VideoAccessPreflight(
            source_url=url,
            bvid=str(api_payload.get("bvid") or bvid) if api_payload.get("bvid") or bvid else None,
            aid=str(api_payload.get("aid") or aid) if api_payload.get("aid") is not None or aid else None,
            api_payload=api_payload,
            api_code=api_result.code,
            api_message=api_result.message,
            skip_reason="bilibili_no_permission" if no_permission else None,
            is_upower_exclusive=is_upower_exclusive,
            is_upower_play=is_upower_play,
        )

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

    def _bbdown_cookie_header(self) -> str | None:
        cookie_path = self.bbdown_cookie_path()
        if not cookie_path.exists():
            return None
        try:
            text = cookie_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        parts = [part.strip() for part in re.split(r"[;\n]+", text) if part.strip()]
        if not parts:
            return None
        return "; ".join(parts)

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
        api_result = self._fetch_api_result(bvid, aid)
        if api_result is None:
            return None
        if api_result.code != 0:
            logger.warning("bilibili api returned non-zero code=%s", api_result.code)
            return None
        return api_result.data

    def _fetch_api_result(self, bvid: str | None, aid: str | None) -> BilibiliApiResult | None:
        if not bvid and not aid:
            return None
        if self._is_cheese_aid(aid):
            return self._fetch_cheese_api_result(aid.removeprefix("cheese:"))
        if bvid:
            query = f"bvid={bvid}"
        else:
            query = f"aid={aid}"
        api_url = f"https://api.bilibili.com/x/web-interface/view?{query}"
        try:
            payload = self._fetch_json_api(api_url)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            logger.warning("failed to fetch bilibili api payload bvid=%s aid=%s", bvid, aid)
            return None
        return self._api_result_from_payload(payload)

    def _fetch_json_api(self, url: str) -> dict[str, Any]:
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.bilibili.com",
        }
        cookie_header = self._bbdown_cookie_header()
        if cookie_header:
            headers["Cookie"] = cookie_header
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.load(response)

    def _wbi_signed_url(self, base_url: str, params: dict[str, str], *, mixin_key: str | None = None) -> str | None:
        mixin_key = mixin_key or self._wbi_mixin_key()
        if not mixin_key:
            return None
        signed_params = {key: value for key, value in params.items()}
        signed_params["wts"] = str(int(time.time()))
        clean_params = {
            key: re.sub(r"[!'()*]", "", str(value))
            for key, value in signed_params.items()
        }
        query = urllib.parse.urlencode(sorted(clean_params.items()))
        w_rid = hashlib.md5(f"{query}{mixin_key}".encode("utf-8")).hexdigest()
        return f"{base_url}?{query}&w_rid={w_rid}"

    def _wbi_mixin_key(self) -> str | None:
        try:
            payload = self._fetch_json_api("https://api.bilibili.com/x/web-interface/nav")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            logger.warning("failed to fetch bilibili nav payload for WBI signing")
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        wbi_img = data.get("wbi_img")
        if not isinstance(wbi_img, dict):
            return None
        img_key = Path(str(wbi_img.get("img_url") or "")).stem
        sub_key = Path(str(wbi_img.get("sub_url") or "")).stem
        raw_key = f"{img_key}{sub_key}"
        if len(raw_key) < 64:
            return None
        return "".join(raw_key[index] for index in WBI_MIXIN_KEY_TABLE)[:32]

    def _api_result_from_payload(self, payload: dict[str, Any]) -> BilibiliApiResult:
        code = payload.get("code")
        try:
            normalized_code = int(code) if code is not None else None
        except (TypeError, ValueError):
            normalized_code = None
        return BilibiliApiResult(
            code=normalized_code,
            message=str(payload.get("message") or payload.get("msg") or "") or None,
            data=payload.get("data") if isinstance(payload.get("data"), dict) else None,
        )

    def _fetch_cheese_api_result(self, ep_id: str) -> BilibiliApiResult | None:
        try:
            season_payload = self._fetch_json_api(f"https://api.bilibili.com/pugv/view/web/season?ep_id={ep_id}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            logger.warning("failed to fetch bilibili cheese season payload ep_id=%s", ep_id)
            return None
        season_result = self._api_result_from_payload(season_payload)
        if season_result.code != 0 or not season_result.data:
            return season_result
        synthetic = self._build_cheese_api_payload(ep_id=ep_id, season_data=season_result.data)
        try:
            play_payload = self._fetch_json_api(
                f"https://api.bilibili.com/pugv/player/web/playurl?ep_id={ep_id}&qn=80&fnval=4048&fourk=1"
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            logger.warning("failed to fetch bilibili cheese playurl payload ep_id=%s", ep_id)
            return None
        play_result = self._api_result_from_payload(play_payload)
        if play_result.code == 0:
            synthetic["is_upower_play"] = True
            return BilibiliApiResult(code=0, message=play_result.message, data=synthetic)
        synthetic["is_upower_play"] = False
        return BilibiliApiResult(code=play_result.code, message=play_result.message, data=synthetic)

    def _build_cheese_api_payload(self, *, ep_id: str, season_data: dict[str, Any]) -> dict[str, Any]:
        episodes = season_data.get("episodes") if isinstance(season_data.get("episodes"), list) else []
        selected: dict[str, Any] | None = None
        selected_index = 1
        for index, episode in enumerate(episodes, start=1):
            if not isinstance(episode, dict):
                continue
            if str(episode.get("id") or episode.get("ep_id") or "") == ep_id:
                selected = episode
                selected_index = index
                break
        if selected is None:
            selected = {}
        owner = self._cheese_owner(season_data)
        try:
            duration = int(selected.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        try:
            pubdate = int(season_data.get("ctime") or season_data.get("publish_time") or 0)
        except (TypeError, ValueError):
            pubdate = 0
        episode_title = str(selected.get("title") or selected.get("index_title") or selected.get("name") or "课程视频")
        cid = selected.get("cid")
        cheese_aid = selected.get("aid")
        return {
            "source_kind": "bilibili_cheese",
            "aid": f"cheese:{ep_id}",
            "bvid": selected.get("bvid"),
            "title": str(season_data.get("title") or episode_title),
            "pubdate": pubdate,
            "duration": duration,
            "is_upower_exclusive": True,
            "is_upower_play": False,
            "cheese_ep_id": ep_id,
            "cheese_season_id": season_data.get("season_id") or season_data.get("id"),
            "cheese_source_aid": str(cheese_aid) if cheese_aid is not None else None,
            "owner": owner,
            "pages": [
                {
                    "page": selected_index,
                    "cid": str(cid) if cid is not None else None,
                    "part": episode_title,
                    "duration": duration,
                }
            ],
        }

    def _cheese_owner(self, season_data: dict[str, Any]) -> dict[str, Any]:
        for key in ("up_info", "owner"):
            owner = season_data.get(key)
            if isinstance(owner, dict):
                return {
                    "mid": owner.get("mid") or owner.get("uid") or "",
                    "name": owner.get("name") or owner.get("uname") or "",
                }
        return {
            "mid": season_data.get("mid") or "",
            "name": season_data.get("up_name") or "",
        }

    def _mark_skipped_from_preflight(self, preflight: VideoAccessPreflight) -> list[dict[str, Any]]:
        api_payload = preflight.api_payload or {}
        creator_id = self._upsert_creator_from_api(api_payload) if api_payload else None
        pages = self._api_pages(api_payload) if api_payload else [PageInfo(page=1, cid=None, part_title="不可用视频", duration_seconds=0)]
        now = utc_now_iso()
        bvid = preflight.bvid
        aid = preflight.aid
        title = str(api_payload.get("title") or preflight.source_url)
        published_at_iso, published_at_raw = self._api_published_at(api_payload)
        results: list[dict[str, Any]] = []
        for page in pages:
            if ingestion_canceled():
                break
            canonical_key = self._canonical_item_key_from_identity(bvid=bvid, aid=aid, source_url=preflight.source_url, page=page)
            existing = self.db.get_item_by_key(canonical_key)
            item_id = existing["item_id"] if existing else stable_id("item", canonical_key)
            item_title = title if len(pages) == 1 and page.part_title == title else f"{title} [P{page.page}] {page.part_title}"
            source_native = build_source_native(
                "bilibili",
                author_name=str((api_payload.get("owner") or {}).get("name") or "") or None,
                extra={
                    "bvid": bvid,
                    "aid": aid,
                    "cid": page.cid,
                    "page": page.page,
                    "part_title": page.part_title,
                    "duration_seconds": page.duration_seconds,
                    "part_count": len(pages),
                    "up_mid": str((api_payload.get("owner") or {}).get("mid") or "") or None,
                    "up_url": self._api_up_url(api_payload),
                    "restriction": {
                        "skip_reason": preflight.skip_reason,
                        "api_code": preflight.api_code,
                        "api_message": preflight.api_message,
                        "is_upower_exclusive": preflight.is_upower_exclusive,
                        "is_upower_play": preflight.is_upower_play,
                    },
                },
            )
            if existing and (is_ready_item_status(existing.get("status")) or is_skip_reingest_item_status(existing.get("status"))):
                item = existing
                reason = "already_ingested" if is_ready_item_status(existing.get("status")) else preflight.skip_reason
            else:
                self.db.upsert_item(
                    {
                        "item_id": item_id,
                        "source_type": "bilibili_video",
                        "canonical_key": canonical_key,
                        "source_url": self._canonical_source_url(bvid, aid, page.page, preflight.source_url),
                        "title": item_title,
                        "creator_id": creator_id,
                        "source_published_at": published_at_iso,
                        "source_published_at_raw": published_at_raw,
                        "source_timezone": "+08:00",
                        "ingested_at": existing["ingested_at"] if existing else now,
                        "group_key": self._group_key_from_identity(bvid=bvid, aid=aid, source_url=preflight.source_url),
                        "group_title": title,
                        "sequence_no": page.page,
                        "variant_label": None,
                        "source_native": source_native,
                        "status": "ignored",
                        "updated_at": now,
                    }
                )
                item = self.db.get_item(item_id)
                reason = preflight.skip_reason
            results.append(
                {
                    "item_id": item["item_id"],
                    "title": item["title"],
                    "status": "skipped",
                    "reason": reason,
                    "source_url": item["source_url"],
                    "group_key": item["group_key"],
                }
            )
        return results

    def _mark_unavailable_from_identity(
        self,
        *,
        source_url: str,
        bvid: str | None,
        aid: str | None,
        reason: str,
        error_text: str,
    ) -> list[dict[str, Any]]:
        return self._mark_skipped_from_preflight(
            VideoAccessPreflight(
                source_url=source_url,
                bvid=bvid,
                aid=aid,
                api_payload=None,
                api_code=None,
                api_message=error_text[:500],
                skip_reason=reason,
                is_upower_exclusive=False,
                is_upower_play=False,
            )
        )

    def _is_bbdown_unavailable_error(self, error_text: str) -> bool:
        unavailable_markers = (
            "Arg_KeyNotFound",
            "访问权限不足",
            "没有权限",
            "无权限",
            "未购买",
            "请先购买",
        )
        return any(marker in error_text for marker in unavailable_markers)

    def _upsert_creator_from_api(self, api_payload: dict[str, Any]) -> str | None:
        owner = api_payload.get("owner")
        if not isinstance(owner, dict):
            return None
        name = str(owner.get("name") or "").strip()
        mid = str(owner.get("mid") or "").strip()
        if not name and not mid:
            return None
        up_url = f"https://space.bilibili.com/{mid}" if mid else None
        creator_key = f"bilibili:creator:{mid or up_url or name}"
        return upsert_creator_record(
            self.db,
            creator_key=creator_key,
            source_type="bilibili_creator",
            display_name=name or mid,
            source_url=up_url,
            source_native=build_creator_native(
                "bilibili",
                display_name=name or mid,
                extra={
                    "up_mid": mid or None,
                    "up_url": up_url,
                },
            ),
        )

    def _api_pages(self, api_payload: dict[str, Any]) -> list[PageInfo]:
        pages = api_payload.get("pages")
        result: list[PageInfo] = []
        if isinstance(pages, list):
            for index, page in enumerate(pages, start=1):
                if not isinstance(page, dict):
                    continue
                result.append(
                    PageInfo(
                        page=int(page.get("page") or index),
                        cid=str(page.get("cid")) if page.get("cid") is not None else None,
                        part_title=str(page.get("part") or api_payload.get("title") or f"P{index}"),
                        duration_seconds=int(page.get("duration") or api_payload.get("duration") or 0),
                    )
                )
        if result:
            return result
        return [
            PageInfo(
                page=1,
                cid=None,
                part_title=str(api_payload.get("title") or "Bilibili video"),
                duration_seconds=int(api_payload.get("duration") or 0),
            )
        ]

    def _api_published_at(self, api_payload: dict[str, Any]) -> tuple[str, str]:
        try:
            published_at = int(api_payload.get("pubdate") or 0)
        except (TypeError, ValueError):
            published_at = 0
        if published_at > 0:
            dt = datetime.fromtimestamp(published_at, tz=timezone(timedelta(hours=8)))
        else:
            dt = datetime.now(tz=timezone(timedelta(hours=8)))
        return dt.isoformat(), dt.strftime("%Y-%m-%d %H:%M:%S %z")

    def _api_up_url(self, api_payload: dict[str, Any]) -> str | None:
        owner = api_payload.get("owner")
        if not isinstance(owner, dict):
            return None
        mid = str(owner.get("mid") or "").strip()
        return f"https://space.bilibili.com/{mid}" if mid else None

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

    @staticmethod
    def _completed_page_result(item: dict[str, Any] | None) -> dict[str, Any] | None:
        if not item:
            return None
        status = item["status"]
        if is_skip_reingest_item_status(status):
            reason = "marked_unavailable"
        elif status in {"transcribed", "extracted", "normalized"}:
            reason = "already_ingested"
        else:
            return None
        return {
            "item_id": item["item_id"],
            "title": item["title"],
            "status": "skipped",
            "reason": reason,
            "source_url": item["source_url"],
            "group_key": item["group_key"],
        }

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
        cached = self._completed_page_result(existing)
        if cached:
            return cached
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
            if path.is_file():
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
                self._run_bbdown_with_multithread_fallback(args)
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
                self._run_bbdown_with_multithread_fallback(args)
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

    def _run_bbdown_with_multithread_fallback(self, args: list[str]) -> None:
        try:
            run_command(args, cwd=self.root)
        except RuntimeError as exc:
            error_text = str(exc)
            if "多线程" not in error_text and "multi-thread" not in error_text.lower():
                raise
            if "--multi-thread" in args:
                raise
            fallback_args = [args[0], "--multi-thread", "false", *args[1:]]
            logger.warning("BBDown multi-thread download failed; retrying with --multi-thread false")
            run_command(fallback_args, cwd=self.root)

    def _canonical_item_key(self, inspection: VideoInspection, page: PageInfo) -> str:
        return self._canonical_item_key_from_identity(
            bvid=inspection.bvid,
            aid=inspection.aid,
            source_url=inspection.source_url,
            page=page,
        )

    def _group_key(self, inspection: VideoInspection) -> str:
        return self._group_key_from_identity(bvid=inspection.bvid, aid=inspection.aid, source_url=inspection.source_url)

    def _canonical_item_key_from_identity(
        self,
        *,
        bvid: str | None,
        aid: str | None,
        source_url: str,
        page: PageInfo,
    ) -> str:
        base = self._video_base_key(bvid, aid, source_url)
        leaf = page.cid or f"p{page.page}"
        return f"bilibili:item:{base}:{leaf}"

    def _group_key_from_identity(self, *, bvid: str | None, aid: str | None, source_url: str) -> str:
        base = self._video_base_key(bvid, aid, source_url)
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

    def _parse_video_identity(self, url: str) -> tuple[str | None, str | None]:
        cheese_match = re.search(r"/cheese/play/ep(\d+)", url, re.IGNORECASE)
        if cheese_match:
            return None, f"cheese:{cheese_match.group(1)}"
        bvid_match = re.search(r"(BV[0-9A-Za-z]+)", url)
        aid_match = re.search(r"/video/av(\d+)", url, re.IGNORECASE)
        return (
            bvid_match.group(1) if bvid_match else None,
            aid_match.group(1) if aid_match else None,
        )

    def _is_cheese_aid(self, aid: str | None) -> bool:
        return bool(aid and aid.startswith("cheese:"))

    def _canonical_source_url(
        self,
        bvid: str | None,
        aid: str | None,
        page_no: int,
        fallback: str,
    ) -> str:
        if self._is_cheese_aid(aid):
            return f"https://www.bilibili.com/cheese/play/ep{aid.removeprefix('cheese:')}"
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
