from __future__ import annotations

import json
import logging
import mimetypes
import re
import shutil
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AppPaths, Settings
from .db import Database
from .storage import item_paths, rel_path, sha256_file, stable_id, write_json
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
            [str(self.settings.bbdown_path), "-info", "--show-all", url],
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
                    str(self.settings.bbdown_path),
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
        existing = self.db.get_creator_by_key(creator_key)
        creator_id = existing["creator_id"] if existing else stable_id("creator", creator_key)
        now = utc_now_iso()
        self.db.upsert_creator(
            {
                "creator_id": creator_id,
                "source_type": "bilibili_creator",
                "canonical_key": creator_key,
                "display_name": inspection.creator_name or inspection.up_url.rsplit("/", 1)[-1],
                "source_url": inspection.up_url,
                "source_native": {
                    "platform": "bilibili",
                    "up_mid": inspection.up_mid,
                    "up_url": inspection.up_url,
                },
                "created_at": existing["created_at"] if existing else now,
                "updated_at": now,
            }
        )
        return creator_id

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
        logger.info("prepared item item_id=%s title=%s", item_id, title)
        raw_audio_path = self._ensure_audio_downloaded(item, inspection, page, source_native)
        self._ensure_audio_probe(item, raw_audio_path)
        extracted_paths = item_paths(self.paths, item["item_id"])
        transcript_json_path = extracted_paths.extracted_dir / "transcript.json"
        transcript_md_path = extracted_paths.extracted_dir / "transcript.md"
        transcript_sparse_md_path = extracted_paths.extracted_dir / "transcript_sparse.md"
        transcript_txt_path = extracted_paths.extracted_dir / "transcript.txt"
        if not transcript_json_path.exists():
            self._transcribe_item(item, raw_audio_path)
        else:
            logger.info("reusing existing transcript json for item_id=%s", item["item_id"])
            self._ensure_rendered_transcript_files(
                item,
                transcript_json_path,
                transcript_md_path,
                transcript_sparse_md_path,
                transcript_txt_path,
            )
            self.db.set_item_status(item_id, "transcribed", utc_now_iso())
        refreshed = self.db.get_item(item_id)
        return {
            "item_id": item_id,
            "title": refreshed["title"],
            "status": refreshed["status"],
            "source_url": refreshed["source_url"],
            "group_key": refreshed["group_key"],
        }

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
                    str(self.settings.bbdown_path),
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
            self._register_file_asset(item["item_id"], "raw_audio", destination, {"kind": "audio"})
            self._register_file_asset(item["item_id"], "raw_metadata", metadata_path, {"kind": "metadata"})
            self.db.set_item_status(item["item_id"], "downloaded", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("downloaded audio item_id=%s path=%s", item["item_id"], destination)
            return destination
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _ensure_audio_probe(self, item: dict[str, Any], audio_path: Path) -> None:
        probe_path = item_paths(self.paths, item["item_id"]).raw_dir / "audio_probe.json"
        if probe_path.exists():
            logger.info("reusing audio probe item_id=%s", item["item_id"])
            return
        logger.info("probing audio item_id=%s", item["item_id"])
        run_id = stable_id("run", f"{item['item_id']}:probe:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "probe",
                "tool_name": "ffprobe",
                "tool_version": None,
                "tool_config_json": {},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            probe = run_command(
                [
                    self.settings.ffprobe_path,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    str(audio_path),
                ],
                cwd=self.root,
            )
            payload = json.loads(probe.stdout)
            write_json(probe_path, payload)
            self._register_file_asset(item["item_id"], "audio_probe", probe_path, {"kind": "probe"})
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("wrote audio probe item_id=%s path=%s", item["item_id"], probe_path)
        except Exception as exc:
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _transcribe_item(self, item: dict[str, Any], audio_path: Path) -> None:
        logger.info("transcribing item_id=%s title=%s", item["item_id"], item["title"])
        run_id = stable_id("run", f"{item['item_id']}:transcribe:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item["item_id"],
                "stage": "transcribe",
                "tool_name": "faster-whisper",
                "tool_version": None,
                "tool_config_json": {
                    "model": self.settings.asr_model,
                    "device": self.settings.asr_device,
                    "compute_type": self.settings.asr_compute_type,
                    "beam_size": self.settings.asr_beam_size,
                    "vad_filter": self.settings.asr_vad_filter,
                },
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            with tmpdir() as temp_root:
                prepared_audio = Path(temp_root) / "transcribe.wav"
                run_command(
                    [
                        self.settings.ffmpeg_path,
                        "-y",
                        "-i",
                        str(audio_path),
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        str(prepared_audio),
                    ],
                    cwd=self.root,
                )
                transcript = self.transcriber.transcribe(prepared_audio)
            extracted_paths = item_paths(self.paths, item["item_id"])
            transcript_json_path = extracted_paths.extracted_dir / "transcript.json"
            transcript_md_path = extracted_paths.extracted_dir / "transcript.md"
            transcript_sparse_md_path = extracted_paths.extracted_dir / "transcript_sparse.md"
            transcript_txt_path = extracted_paths.extracted_dir / "transcript.txt"
            creator_name = item.get("creator_name")
            write_json(transcript_json_path, transcript)
            self._ensure_rendered_transcript_files(
                item,
                transcript_json_path,
                transcript_md_path,
                transcript_sparse_md_path,
                transcript_txt_path,
            )
            segment_rows = []
            for segment in transcript["segments"]:
                segment_rows.append(
                    {
                        "segment_id": stable_id("seg", f"{item['item_id']}:{segment['segment_index']}"),
                        "item_id": item["item_id"],
                        "segment_index": segment["segment_index"],
                        "start_ms": int(round(segment["start"] * 1000)),
                        "end_ms": int(round(segment["end"] * 1000)),
                        "text": segment["text"],
                        "avg_logprob": segment["avg_logprob"],
                        "no_speech_prob": segment["no_speech_prob"],
                        "compression_ratio": segment["compression_ratio"],
                        "language": transcript.get("language"),
                    }
                )
            self.db.replace_transcript_segments(item["item_id"], segment_rows)
            self._register_file_asset(item["item_id"], "transcript_json", transcript_json_path, {"kind": "transcript_json"})
            self.db.set_item_status(item["item_id"], "transcribed", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("transcribed item_id=%s segments=%s", item["item_id"], len(segment_rows))
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _ensure_rendered_transcript_files(
        self,
        item: dict[str, Any],
        transcript_json_path: Path,
        transcript_md_path: Path,
        transcript_sparse_md_path: Path,
        transcript_txt_path: Path,
    ) -> None:
        creator_name = item.get("creator_name")
        transcript = json.loads(transcript_json_path.read_text(encoding="utf-8"))
        if not transcript_md_path.exists():
            transcript_md = self.transcriber.render_markdown(item, creator_name, transcript)
            transcript_md_path.write_text(transcript_md, encoding="utf-8")
        if not transcript_sparse_md_path.exists():
            transcript_sparse_md = self.transcriber.render_sparse_markdown(
                item,
                creator_name,
                transcript,
                self.settings.sparse_timestamp_seconds,
            )
            transcript_sparse_md_path.write_text(transcript_sparse_md, encoding="utf-8")
        if not transcript_txt_path.exists():
            transcript_txt = self.transcriber.render_plain_text(item, creator_name, transcript)
            transcript_txt_path.write_text(transcript_txt, encoding="utf-8")
        self._register_file_asset(item["item_id"], "transcript_md", transcript_md_path, {"kind": "transcript_md"})
        self._register_file_asset(
            item["item_id"],
            "transcript_sparse_md",
            transcript_sparse_md_path,
            {
                "kind": "transcript_sparse_md",
                "timestamp_interval_seconds": self.settings.sparse_timestamp_seconds,
            },
        )
        self._register_file_asset(item["item_id"], "transcript_txt", transcript_txt_path, {"kind": "transcript_txt"})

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
        payload = {
            "platform": "bilibili",
            "bvid": inspection.bvid,
            "aid": inspection.aid,
            "cid": page.cid,
            "page": page.page,
            "part_title": page.part_title,
            "duration_seconds": page.duration_seconds,
            "part_count": len(inspection.pages),
            "up_mid": inspection.up_mid,
            "up_url": inspection.up_url,
        }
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

    def _register_file_asset(self, item_id: str, asset_type: str, path: Path, metadata_json: dict[str, Any]) -> None:
        mime_type = mimetypes.guess_type(path.name)[0]
        self.db.upsert_asset(
            {
                "asset_id": stable_id("asset", f"{item_id}:{asset_type}:{path.name}"),
                "item_id": item_id,
                "asset_type": asset_type,
                "rel_path": rel_path(self.root, path),
                "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
                "mime_type": mime_type,
                "metadata_json": metadata_json,
                "created_at": utc_now_iso(),
            }
        )
        logger.info("registered asset item_id=%s asset_type=%s path=%s", item_id, asset_type, path)

    def _find_downloaded_audio(self, temp_dir: Path) -> Path | None:
        candidates = []
        for extension in (".m4a", ".aac", ".mp3", ".flac", ".wav", ".mp4"):
            candidates.extend(temp_dir.rglob(f"*{extension}"))
        candidates = [path for path in candidates if path.is_file()]
        if not candidates:
            return None
        candidates.sort(key=lambda path: path.stat().st_size, reverse=True)
        return candidates[0]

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
