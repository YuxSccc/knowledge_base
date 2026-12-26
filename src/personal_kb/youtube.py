from __future__ import annotations

import html
import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import build_creator_native, build_source_native, is_skip_reingest_item_status, upsert_creator_record
from .media_common import MediaItemPipeline
from .storage import item_paths, stable_id, write_json
from .transcription import Transcriber
from .utils import tmpdir, utc_now_iso

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = (".mp4", ".webm", ".mkv", ".mov", ".avi", ".flv")
YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}


@dataclass(frozen=True)
class YouTubeInspection:
    source_url: str
    video_id: str
    title: str
    creator_name: str | None
    creator_url: str | None
    channel_id: str | None
    duration_seconds: float | None
    published_at_iso: str
    published_at_raw: str
    info: dict[str, Any]


class YouTubeIngestor:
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
        logger.info("ingesting youtube url=%s", url)
        inspection = self.inspect(url)
        existing = self.db.get_item_by_key(self._canonical_item_key(inspection))
        item_id = existing["item_id"] if existing else stable_id("item", self._canonical_item_key(inspection))
        if existing and is_skip_reingest_item_status(existing.get("status")):
            return [
                {
                    "item_id": item_id,
                    "title": existing["title"],
                    "status": "skipped",
                    "reason": "marked_unavailable",
                    "source_url": existing["source_url"],
                    "group_key": existing["group_key"],
                }
            ]
        creator_id = self._upsert_creator(inspection)
        item_dir = item_paths(self.paths, item_id)
        item_dir.ensure()
        now = utc_now_iso()
        source_native = self._source_native(inspection)
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": "youtube_video",
                "canonical_key": self._canonical_item_key(inspection),
                "source_url": self._canonical_source_url(inspection),
                "title": inspection.title,
                "creator_id": creator_id,
                "source_published_at": inspection.published_at_iso,
                "source_published_at_raw": inspection.published_at_raw,
                "source_timezone": "+00:00",
                "ingested_at": existing["ingested_at"] if existing else now,
                "group_key": self._group_key(inspection),
                "group_title": inspection.title,
                "sequence_no": 1,
                "variant_label": None,
                "source_native": source_native,
                "status": existing["status"] if existing else "pending",
                "updated_at": now,
            }
        )
        item = self.db.get_item(item_id)
        assert item is not None
        raw_video_path = self._ensure_video_downloaded(item, inspection, source_native)
        self.media.ensure_probe(
            item,
            raw_video_path,
            probe_filename="media_probe.json",
            asset_type="media_probe",
            log_label="youtube video",
        )
        if not self._ensure_subtitle_transcript(item, inspection):
            self.media.ensure_transcript(item, raw_video_path, log_label="youtube video")
        refreshed = self.db.get_item(item_id) or item
        return [
            {
                "item_id": item_id,
                "title": refreshed["title"],
                "status": refreshed["status"],
                "source_url": refreshed["source_url"],
                "group_key": refreshed["group_key"],
            }
        ]

    def retry_download(self, item: dict[str, Any]) -> None:
        inspection = self.inspect(item["source_url"])
        if self._canonical_item_key(inspection) != item["canonical_key"]:
            raise ValueError("YouTube video ID changed. Check the original video link.")
        self._ensure_video_downloaded(item, inspection, self._source_native(inspection))
        self._ensure_subtitle_transcript(item, inspection)

    def inspect(self, url: str) -> YouTubeInspection:
        yt_dlp = _load_yt_dlp()
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
            info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict):
            raise RuntimeError("yt-dlp did not return video metadata")
        if info.get("_type") == "playlist":
            raise RuntimeError("youtube playlists are not supported yet; use a single video URL")
        video_id = str(info.get("id") or "").strip()
        if not video_id:
            raise RuntimeError("yt-dlp metadata missing video id")
        title = str(info.get("title") or video_id).strip()
        return YouTubeInspection(
            source_url=url,
            video_id=video_id,
            title=title,
            creator_name=_first_non_empty(info.get("uploader"), info.get("channel")),
            creator_url=_first_non_empty(info.get("uploader_url"), info.get("channel_url")),
            channel_id=_first_non_empty(info.get("channel_id"), info.get("uploader_id")),
            duration_seconds=_float_or_none(info.get("duration")),
            published_at_iso=_published_at_iso(info),
            published_at_raw=str(info.get("upload_date") or info.get("timestamp") or ""),
            info=info,
        )

    def _upsert_creator(self, inspection: YouTubeInspection) -> str | None:
        if not inspection.creator_name and not inspection.creator_url:
            return None
        creator_key = f"youtube:creator:{inspection.channel_id or inspection.creator_url or inspection.creator_name}"
        display_name = inspection.creator_name or str(inspection.creator_url).rsplit("/", 1)[-1]
        return upsert_creator_record(
            self.db,
            creator_key=creator_key,
            source_type="youtube_creator",
            display_name=display_name,
            source_url=inspection.creator_url,
            source_native=build_creator_native(
                "youtube",
                display_name=display_name,
                extra={
                    "channel_id": inspection.channel_id,
                    "channel_url": inspection.creator_url,
                },
            ),
        )

    def _ensure_video_downloaded(
        self,
        item: dict[str, Any],
        inspection: YouTubeInspection,
        source_native: dict[str, Any],
    ) -> Path:
        raw_assets = self.db.get_assets(item["item_id"], "raw_video")
        if raw_assets:
            path = self.root / raw_assets[0]["rel_path"]
            if path.is_file():
                logger.info("reusing youtube raw video item_id=%s path=%s", item["item_id"], path)
                return path

        yt_dlp = _load_yt_dlp()
        run_id = stable_id("run", f"{item['item_id']}:youtube_download:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "download",
                "tool_name": "yt-dlp",
                "tool_version": getattr(yt_dlp.version, "__version__", None),
                "tool_config_json": {"format": "bv*+ba/best", "merge_output_format": "mp4"},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            with tmpdir() as temp_root:
                temp_dir = Path(temp_root)
                outtmpl = str(temp_dir / "%(id)s.%(ext)s")
                opts = {
                    "format": "bv*+ba/best",
                    "merge_output_format": "mp4",
                    "outtmpl": outtmpl,
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                }
                ffmpeg_path = Path(self.settings.ffmpeg_path)
                if ffmpeg_path.exists():
                    opts["ffmpeg_location"] = str(ffmpeg_path)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([inspection.source_url])
                downloaded = _find_largest_file(temp_dir, VIDEO_EXTENSIONS)
                if downloaded is None:
                    raise RuntimeError(f"yt-dlp did not produce a video file under {temp_dir}")
                destination = item_paths(self.paths, item["item_id"]).raw_dir / f"video{downloaded.suffix.lower()}"
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(downloaded), str(destination))

            metadata_path = item_paths(self.paths, item["item_id"]).raw_dir / "source_metadata.json"
            source_metadata = {
                "source_type": "youtube_video",
                "source_url": item["source_url"],
                "video_id": inspection.video_id,
                "source_native": source_native,
                "yt_dlp_info": _compact_info(inspection.info),
            }
            write_json(metadata_path, source_metadata)
            self.media.register_asset(item["item_id"], "raw_video", destination, {"kind": "video", "tool": "yt-dlp"})
            self.media.register_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            return destination
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _ensure_subtitle_transcript(self, item: dict[str, Any], inspection: YouTubeInspection) -> bool:
        transcript_json_path = item_paths(self.paths, item["item_id"]).extracted_dir / "transcript.json"
        if transcript_json_path.exists():
            self.media.ensure_rendered_transcript_files(item, transcript_json_path)
            self.db.set_item_status(item["item_id"], "transcribed", utc_now_iso())
            return True

        yt_dlp = _load_yt_dlp()
        run_id = stable_id("run", f"{item['item_id']}:youtube_subtitles:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "subtitle",
                "tool_name": "yt-dlp",
                "tool_version": getattr(yt_dlp.version, "__version__", None),
                "tool_config_json": {"languages": _subtitle_languages()},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            with tmpdir() as temp_root:
                temp_dir = Path(temp_root)
                opts = {
                    "skip_download": True,
                    "writesubtitles": True,
                    "writeautomaticsub": True,
                    "subtitleslangs": _subtitle_languages(),
                    "subtitlesformat": "vtt",
                    "outtmpl": str(temp_dir / "%(id)s.%(ext)s"),
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                }
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([inspection.source_url])
                subtitle_path = _select_subtitle_file(temp_dir)
                if subtitle_path is None:
                    self.db.finish_run(run_id, "skipped", utc_now_iso(), "no subtitles available")
                    return False
                segments = _parse_vtt_segments(subtitle_path)
                if not segments:
                    self.db.finish_run(run_id, "skipped", utc_now_iso(), "empty subtitle file")
                    return False
                subtitle_dest = item_paths(self.paths, item["item_id"]).raw_dir / subtitle_path.name
                subtitle_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(subtitle_path), str(subtitle_dest))

            transcript = {
                "language": _subtitle_language_from_name(subtitle_dest.name),
                "language_probability": None,
                "duration": inspection.duration_seconds,
                "duration_after_vad": inspection.duration_seconds,
                "all_language_probs": None,
                "segments": segments,
                "model": "yt-dlp-subtitles",
                "device": None,
                "compute_type": None,
                "beam_size": None,
                "vad_filter": False,
            }
            write_json(transcript_json_path, transcript)
            self.media.ensure_rendered_transcript_files(item, transcript_json_path)
            self.media.register_asset(item["item_id"], "transcript_json", transcript_json_path, {"kind": "transcript_json", "source": "youtube_subtitles"})
            self.media.register_asset(item["item_id"], "raw_subtitle", subtitle_dest, {"kind": "subtitle", "format": "vtt"})
            self.db.replace_transcript_segments(item["item_id"], _segment_rows(item["item_id"], transcript))
            self.db.set_item_status(item["item_id"], "transcribed", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            return True
        except Exception as exc:
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            logger.warning("youtube subtitle extraction failed item_id=%s: %s", item["item_id"], exc)
            return False

    def _canonical_item_key(self, inspection: YouTubeInspection) -> str:
        return f"youtube:item:{inspection.video_id}"

    def _group_key(self, inspection: YouTubeInspection) -> str:
        return f"youtube:group:{inspection.video_id}"

    def _canonical_source_url(self, inspection: YouTubeInspection) -> str:
        return f"https://www.youtube.com/watch?v={inspection.video_id}"

    def _source_native(self, inspection: YouTubeInspection) -> dict[str, Any]:
        return build_source_native(
            "youtube",
            author_name=inspection.creator_name,
            extra={
                "video_id": inspection.video_id,
                "duration_seconds": inspection.duration_seconds,
                "channel_id": inspection.channel_id,
                "channel_url": inspection.creator_url,
                "webpage_url": self._canonical_source_url(inspection),
            },
        )


def is_youtube_video_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host_without_www = host[4:]
    else:
        host_without_www = host
    if host_without_www not in YOUTUBE_HOSTS:
        return False
    if host_without_www == "youtu.be":
        return bool(parsed.path.strip("/"))
    if parsed.path == "/watch" and parse_qs(parsed.query).get("v"):
        return True
    if parsed.path.startswith("/shorts/") and parsed.path.strip("/").split("/", 1)[-1]:
        return True
    return False


def _load_yt_dlp() -> Any:
    try:
        import yt_dlp  # type: ignore[import-not-found]
    except ModuleNotFoundError as exc:
        raise RuntimeError("yt-dlp is required for YouTube ingestion. Install with: pip install yt-dlp") from exc
    return yt_dlp


def _published_at_iso(info: dict[str, Any]) -> str:
    timestamp = info.get("timestamp") or info.get("release_timestamp")
    if timestamp is not None:
        try:
            return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            pass
    upload_date = str(info.get("upload_date") or "").strip()
    if re.fullmatch(r"\d{8}", upload_date):
        dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return utc_now_iso()


def _first_non_empty(*values: Any) -> str | None:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _compact_info(info: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "id",
        "title",
        "webpage_url",
        "uploader",
        "uploader_url",
        "channel",
        "channel_id",
        "channel_url",
        "duration",
        "upload_date",
        "timestamp",
        "thumbnail",
    ]
    return {key: info.get(key) for key in keys if info.get(key) not in (None, "", [], {})}


def _subtitle_languages() -> list[str]:
    return ["zh-Hans", "zh-Hant", "zh-CN", "zh-TW", "zh", "en"]


def _find_largest_file(root: Path, suffixes: tuple[str, ...]) -> Path | None:
    candidates = [
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in suffixes and not path.name.endswith(".part")
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_size)


def _select_subtitle_file(root: Path) -> Path | None:
    files = [path for path in root.rglob("*.vtt") if path.is_file()]
    if not files:
        return None
    priority = _subtitle_languages()

    def score(path: Path) -> tuple[int, int]:
        name = path.name.lower()
        lang_score = next((idx for idx, lang in enumerate(priority) if f".{lang.lower()}." in name), len(priority))
        return (lang_score, -path.stat().st_size)

    return sorted(files, key=score)[0]


def _subtitle_language_from_name(name: str) -> str:
    lower = name.lower()
    for lang in _subtitle_languages():
        if f".{lang.lower()}." in lower:
            return lang
    return "unknown"


def _parse_vtt_segments(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", text)
    segments: list[dict[str, Any]] = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines or lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        timing_index = next((idx for idx, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        start_raw, end_raw = lines[timing_index].split("-->", 1)
        start = _parse_vtt_timestamp(start_raw.strip())
        end = _parse_vtt_timestamp(end_raw.split()[0].strip())
        content = _clean_vtt_text(" ".join(lines[timing_index + 1 :]))
        if start is None or end is None or not content:
            continue
        if segments and content == segments[-1]["text"] and abs(start - float(segments[-1]["start"])) < 1.0:
            continue
        segments.append(
            {
                "segment_index": len(segments),
                "start": start,
                "end": end,
                "text": content,
                "avg_logprob": None,
                "compression_ratio": None,
                "no_speech_prob": None,
            }
        )
    return segments


def _parse_vtt_timestamp(value: str) -> float | None:
    match = re.fullmatch(r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})", value)
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    millis = int(match.group(4))
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def _clean_vtt_text(value: str) -> str:
    cleaned = re.sub(r"<[^>]+>", "", value)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def _segment_rows(item_id: str, transcript: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for segment in transcript["segments"]:
        rows.append(
            {
                "segment_id": stable_id("seg", f"{item_id}:{segment['segment_index']}"),
                "item_id": item_id,
                "segment_index": segment["segment_index"],
                "start_ms": int(round(float(segment["start"]) * 1000)),
                "end_ms": int(round(float(segment["end"]) * 1000)),
                "text": segment["text"],
                "avg_logprob": segment.get("avg_logprob"),
                "no_speech_prob": segment.get("no_speech_prob"),
                "compression_ratio": segment.get("compression_ratio"),
                "language": transcript.get("language"),
            }
        )
    return rows
