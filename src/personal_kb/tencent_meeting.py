from __future__ import annotations

import json
import logging
import re
import shlex
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import (
    build_creator_native,
    build_source_native,
    is_ready_item_status,
    upsert_creator_record,
)
from .media_common import MediaItemPipeline
from .storage import item_paths, stable_id, write_json
from .transcription import Transcriber
from .utils import utc_now_iso

logger = logging.getLogger(__name__)

TENCENT_MEETING_FILENAME_PATTERN = re.compile(
    r"^TM-(?P<recorded_at>\d{14})-(?P<recording_id>\d+)-recording-(?P<sequence>\d+)(?:_(?P<variant>[A-Za-z0-9_-]+))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CurlRecipe:
    raw_text: str
    method: str
    url: str
    headers: dict[str, str]


@dataclass(frozen=True)
class MeetingUserMeta:
    display_title: str | None
    organization_name: str | None
    author_name: str | None


@dataclass(frozen=True)
class MeetingInspection:
    canonical_key: str
    meeting_key: str
    source_url: str
    request_url: str
    request_method: str
    request_headers: dict[str, str]
    request_metadata: dict[str, Any]
    raw_filename: str
    title: str
    creator_name: str | None
    published_at_raw: str
    published_at_iso: str
    source_timezone: str | None
    recording_id: str | None
    sequence_no: int | None
    variant_label: str | None
    source_native: dict[str, Any]


def is_tencent_meeting_curl_recipe(text: str) -> bool:
    curl_text = _extract_curl_text(text)
    if curl_text is None:
        return False
    return "meeting.tencent.com" in curl_text or ".cos.meeting.tencent.com/" in curl_text or "TM-" in curl_text


class TencentMeetingRecordingIngestor:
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

    def add(self, recipe_text: str, *, user_meta: MeetingUserMeta | None = None) -> list[dict[str, Any]]:
        logger.info("ingesting tencent meeting recording from curl recipe")
        base = self.inspect(recipe_text)
        existing = self.get_existing_item_for_recipe(recipe_text)
        if existing:
            logger.info("reusing existing tencent meeting item_id=%s", existing["item_id"])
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
        user_meta = user_meta or self._prompt_user_meta(base)
        inspection = self.inspect(recipe_text, user_meta=user_meta)
        creator_id = self._upsert_creator(inspection)
        result = self._ingest_recording(inspection, creator_id)
        return [result]

    def inspect(self, recipe_text: str, *, user_meta: MeetingUserMeta | None = None) -> MeetingInspection:
        recipe = self._parse_curl_recipe(recipe_text)
        parsed_url = urlparse(recipe.url)
        raw_filename = Path(parsed_url.path).name
        stem = Path(raw_filename).stem
        timestamp_match = TENCENT_MEETING_FILENAME_PATTERN.match(stem)
        local_tz = datetime.now().astimezone().tzinfo
        if timestamp_match:
            published_dt = datetime.strptime(timestamp_match.group("recorded_at"), "%Y%m%d%H%M%S").replace(tzinfo=local_tz)
            recording_id = timestamp_match.group("recording_id")
            sequence_no = int(timestamp_match.group("sequence"))
            variant_label = (timestamp_match.group("variant") or "").strip() or None
            published_at_raw = timestamp_match.group("recorded_at")
        else:
            published_dt = datetime.now().astimezone()
            recording_id = None
            sequence_no = None
            variant_label = None
            published_at_raw = published_dt.isoformat()

        canonical_url = self._canonical_source_url(recipe.url)
        if timestamp_match and recording_id:
            meeting_key = f"{published_at_raw}:{recording_id}"
        else:
            meeting_key = canonical_url
        canonical_key = f"tencent_meeting:recording:{meeting_key}"
        display_title = (user_meta.display_title.strip() if user_meta and user_meta.display_title else "")
        if display_title:
            title = f"{display_title} [{published_dt.strftime('%Y-%m-%d %H:%M')}]"
        else:
            title = stem
        creator_name = (user_meta.author_name.strip() if user_meta and user_meta.author_name else "") or None
        organization_name = (user_meta.organization_name.strip() if user_meta and user_meta.organization_name else "") or None

        user_meta_payload = {
            "display_title": display_title or None,
            "organization_name": organization_name,
            "author_name": creator_name,
        }
        user_meta_payload = {key: value for key, value in user_meta_payload.items() if value}
        source_native = build_source_native(
            "tencent_meeting",
            author_name=creator_name,
            organization_name=organization_name,
            organization_aliases=[organization_name] if organization_name else [],
            user_meta=user_meta_payload or None,
            extra={
                "request_source": "curl",
                "meeting_key": meeting_key,
                "canonical_url": canonical_url,
                "raw_filename": raw_filename,
                "recorded_at_raw": published_at_raw,
                "recording_id": recording_id,
                "sequence_no": sequence_no,
                "variant_label": variant_label,
            },
        )

        return MeetingInspection(
            canonical_key=canonical_key,
            meeting_key=meeting_key,
            source_url=canonical_url,
            request_url=recipe.url,
            request_method=recipe.method,
            request_headers=recipe.headers,
            request_metadata=self._request_metadata(recipe),
            raw_filename=raw_filename,
            title=title,
            creator_name=creator_name,
            published_at_raw=published_at_raw,
            published_at_iso=published_dt.isoformat(),
            source_timezone=published_dt.isoformat()[-6:],
            recording_id=recording_id,
            sequence_no=sequence_no,
            variant_label=variant_label,
            source_native=source_native,
        )

    def get_existing_item_for_recipe(self, recipe_text: str) -> dict[str, Any] | None:
        inspection = self.inspect(recipe_text)
        record = self.db.get_item_by_key(inspection.canonical_key)
        if not record:
            return None
        item = self.db.get_item(record["item_id"])
        if not item:
            return None
        if is_ready_item_status(item.get("status")):
            return item
        return None

    def recipe_to_canonical_key(self, recipe_text: str) -> str:
        return self.inspect(recipe_text).canonical_key

    def _ingest_recording(self, inspection: MeetingInspection, creator_id: str | None) -> dict[str, Any]:
        existing = self.db.get_item_by_key(inspection.canonical_key)
        item_id = existing["item_id"] if existing else stable_id("item", inspection.canonical_key)
        item_dir = item_paths(self.paths, item_id)
        item_dir.ensure()
        now = utc_now_iso()
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "tencent_meeting_recording",
                "canonical_key": inspection.canonical_key,
                "source_url": inspection.source_url,
                "title": inspection.title,
                "creator_id": creator_id,
                "source_published_at": inspection.published_at_iso,
                "source_published_at_raw": inspection.published_at_raw,
                "source_timezone": inspection.source_timezone,
                "ingested_at": existing["ingested_at"] if existing else now,
                "group_key": inspection.meeting_key,
                "group_title": inspection.title,
                "sequence_no": inspection.sequence_no,
                "variant_label": inspection.variant_label,
                "source_native": inspection.source_native,
                "status": existing["status"] if existing else "pending",
                "updated_at": now,
            }
        )
        item = self.db.get_item(item_id)
        raw_video_path = self._ensure_downloaded(item, inspection)
        self.media.ensure_probe(
            item,
            raw_video_path,
            probe_filename="media_probe.json",
            asset_type="media_probe",
            log_label="media",
        )
        self.media.ensure_transcript(item, raw_video_path, log_label="tencent meeting")
        refreshed = self.db.get_item(item_id)
        return {
            "item_id": item_id,
            "title": refreshed["title"],
            "status": refreshed["status"],
            "source_url": refreshed["source_url"],
            "group_key": refreshed["group_key"],
        }

    def _prompt_user_meta(self, inspection: MeetingInspection) -> MeetingUserMeta:
        import sys

        if not sys.stdin.isatty() or not sys.stdout.isatty():
            return MeetingUserMeta(display_title=None, organization_name=None, author_name=None)
        print(f"检测到腾讯会议录制: {inspection.raw_filename}", file=sys.stderr)
        print(f"录制时间: {inspection.published_at_iso}", file=sys.stderr)
        display_title = input("标题标记（可空，例如 周会）: ").strip()
        organization_name = input("组织（可空）: ").strip()
        author_name = input("作者/主讲人（可空）: ").strip()
        return MeetingUserMeta(
            display_title=display_title or None,
            organization_name=organization_name or None,
            author_name=author_name or None,
        )

    def _parse_curl_recipe(self, recipe_text: str) -> CurlRecipe:
        extracted = _extract_curl_text(recipe_text)
        if extracted is None:
            raise ValueError("unsupported curl recipe")
        normalized = extracted.replace("\\\n", " ").strip()
        tokens = shlex.split(normalized, posix=True)
        if not tokens or tokens[0] != "curl":
            raise ValueError("unsupported curl recipe")
        method = "GET"
        headers: dict[str, str] = {}
        url = ""
        idx = 1
        while idx < len(tokens):
            token = tokens[idx]
            if not token.startswith("-") and not url:
                url = token
                idx += 1
                continue
            if token in {"-H", "--header"} and idx + 1 < len(tokens):
                line = tokens[idx + 1]
                name, _, value = line.partition(":")
                if not _:
                    raise ValueError(f"invalid curl header: {line}")
                headers[name.strip()] = value.strip()
                idx += 2
                continue
            if token in {"-b", "--cookie"} and idx + 1 < len(tokens):
                headers["cookie"] = tokens[idx + 1].strip()
                idx += 2
                continue
            if token in {"-X", "--request"} and idx + 1 < len(tokens):
                method = tokens[idx + 1].strip().upper() or "GET"
                idx += 2
                continue
            if token in {"--compressed", "--insecure", "--location"}:
                idx += 1
                continue
            idx += 1
        if not url:
            raise ValueError("curl recipe missing url")
        return CurlRecipe(raw_text=recipe_text, method=method, url=url, headers=headers)

    def _canonical_source_url(self, url: str) -> str:
        parsed = urlparse(url)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))

    def _request_metadata(self, recipe: CurlRecipe) -> dict[str, Any]:
        redacted_headers: dict[str, str] = {}
        for name, value in recipe.headers.items():
            if name.lower() == "cookie":
                redacted_headers[name] = "<redacted>"
            else:
                redacted_headers[name] = value
        return {
            "request_source": "curl",
            "method": recipe.method,
            "request_url": self._redact_url(recipe.url),
            "header_names": sorted(recipe.headers.keys()),
            "headers": redacted_headers,
            "has_cookie": any(name.lower() == "cookie" for name in recipe.headers),
        }

    def _redact_url(self, url: str) -> str:
        parsed = urlparse(url)
        if not parsed.query:
            return url
        redacted_query = urlencode([(key, "<redacted>") for key, _ in parse_qsl(parsed.query, keep_blank_values=True)])
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, redacted_query, parsed.fragment))

    def _upsert_creator(self, inspection: MeetingInspection) -> str | None:
        if not inspection.creator_name:
            return None
        creator_key = f"tencent_meeting:creator:{inspection.creator_name}"
        organization_name = inspection.source_native.get("organization_name")
        organization_aliases = inspection.source_native.get("organization_aliases") or []
        return upsert_creator_record(
            self.db,
            creator_key=creator_key,
            source_type="tencent_meeting_creator",
            display_name=inspection.creator_name,
            source_url=None,
            source_native=build_creator_native(
                "tencent_meeting",
                display_name=inspection.creator_name,
                organization_name=organization_name,
                organization_aliases=organization_aliases,
            ),
        )

    def _ensure_downloaded(self, item: dict[str, Any], inspection: MeetingInspection) -> Path:
        raw_assets = self.db.get_assets(item["item_id"], "raw_video")
        if raw_assets:
            path = self.root / raw_assets[0]["rel_path"]
            if path.exists():
                logger.info("reusing raw meeting video item_id=%s path=%s", item["item_id"], path)
                return path

        destination = item_paths(self.paths, item["item_id"]).raw_dir / f"video{Path(inspection.raw_filename).suffix.lower() or '.mp4'}"
        metadata_path = item_paths(self.paths, item["item_id"]).raw_dir / "source_metadata.json"
        if destination.exists() and metadata_path.is_file():
            logger.info("recovering completed meeting download item_id=%s path=%s", item["item_id"], destination)
            self.media.register_asset(item["item_id"], "raw_video", destination, {"kind": "video"})
            self.media.register_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            return destination

        logger.info("downloading tencent meeting video item_id=%s", item["item_id"])
        run_id = stable_id("run", f"{item['item_id']}:download:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "download",
                "tool_name": "httpx",
                "tool_version": None,
                "tool_config_json": {"source_url": inspection.source_url, "method": inspection.request_method},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            timeout = httpx.Timeout(connect=30.0, read=None, write=30.0, pool=30.0)
            with httpx.Client(follow_redirects=True, timeout=timeout) as client:
                with client.stream(
                    inspection.request_method,
                    inspection.request_url,
                    headers=inspection.request_headers,
                ) as response:
                    response.raise_for_status()
                    with destination.open("wb") as handle:
                        for chunk in response.iter_bytes():
                            if chunk:
                                handle.write(chunk)

            write_json(
                metadata_path,
                {
                    "source_type": "tencent_meeting_recording",
                    "source_url": inspection.source_url,
                    "request_metadata": inspection.request_metadata,
                    "source_native": inspection.source_native,
                },
            )
            self.media.register_asset(item["item_id"], "raw_video", destination, {"kind": "video"})
            self.media.register_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            return destination
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise


def _extract_curl_text(text: str) -> str | None:
    stripped = text.strip()
    if stripped.lower().startswith("curl "):
        return stripped
    match = re.search(r"(^|\n)\s*curl\s+", text, re.IGNORECASE)
    if not match:
        return None
    return text[match.start():].strip()
