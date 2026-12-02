from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import register_file_asset
from .storage import item_paths, stable_id, write_json
from .transcription import Transcriber
from .utils import run_command, tmpdir, utc_now_iso

logger = logging.getLogger(__name__)


ProbeValidator = Callable[[dict[str, Any], dict[str, Any]], None]


class MediaItemPipeline:
    def __init__(
        self,
        *,
        root: Path,
        paths: AppPaths,
        settings: Settings,
        db: Database,
        transcriber: Transcriber,
    ) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.transcriber = transcriber

    def register_asset(
        self,
        item_id: str,
        asset_type: str,
        path: Path,
        metadata_json: dict[str, Any],
        *,
        published_path: Path | None = None,
    ) -> None:
        register_file_asset(
            self.db,
            root=self.root,
            item_id=item_id,
            asset_type=asset_type,
            path=path,
            metadata_json=metadata_json,
            published_path=published_path,
        )
        logger.info("registered asset item_id=%s asset_type=%s path=%s", item_id, asset_type, path)

    def ensure_probe(
        self,
        item: dict[str, Any],
        media_path: Path,
        *,
        probe_filename: str,
        asset_type: str,
        log_label: str,
        validator: ProbeValidator | None = None,
    ) -> Path:
        probe_path = item_paths(self.paths, item["item_id"]).raw_dir / probe_filename
        if probe_path.exists():
            logger.info("reusing %s probe item_id=%s", log_label, item["item_id"])
            return probe_path
        logger.info("probing %s item_id=%s", log_label, item["item_id"])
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
                    str(media_path),
                ],
                cwd=self.root,
            )
            payload = json.loads(probe.stdout)
            if validator is not None:
                validator(item, payload)
            write_json(probe_path, payload)
            self.register_asset(item["item_id"], asset_type, probe_path, {"kind": "probe"})
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            return probe_path
        except Exception as exc:
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def ensure_transcript(
        self, item: dict[str, Any], media_path: Path, *, log_label: str, extracted_dir: Path | None = None
    ) -> None:
        extracted_dir = extracted_dir or item_paths(self.paths, item["item_id"]).extracted_dir
        transcript_json_path = extracted_dir / "transcript.json"
        if transcript_json_path.exists():
            logger.info("reusing existing transcript json for item_id=%s", item["item_id"])
            self.ensure_rendered_transcript_files(item, transcript_json_path)
            self.db.set_item_status(item["item_id"], "transcribed", utc_now_iso())
            return
        self._transcribe_item(item, media_path, log_label=log_label, transcript_json_path=transcript_json_path)

    def ensure_rendered_transcript_files(self, item: dict[str, Any], transcript_json_path: Path) -> None:
        extracted_dir = transcript_json_path.parent
        published_dir = item_paths(self.paths, item["item_id"]).extracted_dir
        transcript_md_path = extracted_dir / "transcript.md"
        transcript_sparse_md_path = extracted_dir / "transcript_sparse.md"
        transcript_txt_path = extracted_dir / "transcript.txt"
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
        self.register_asset(
            item["item_id"], "transcript_md", transcript_md_path, {"kind": "transcript_md"},
            published_path=published_dir / transcript_md_path.name,
        )
        self.register_asset(
            item["item_id"],
            "transcript_sparse_md",
            transcript_sparse_md_path,
            {
                "kind": "transcript_sparse_md",
                "timestamp_interval_seconds": self.settings.sparse_timestamp_seconds,
            },
            published_path=published_dir / transcript_sparse_md_path.name,
        )
        self.register_asset(
            item["item_id"], "transcript_txt", transcript_txt_path, {"kind": "transcript_txt"},
            published_path=published_dir / transcript_txt_path.name,
        )

    def _transcribe_item(
        self, item: dict[str, Any], media_path: Path, *, log_label: str, transcript_json_path: Path
    ) -> None:
        logger.info("transcribing %s item_id=%s title=%s", log_label, item["item_id"], item["title"])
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
                        str(media_path),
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
            write_json(transcript_json_path, transcript)
            self.ensure_rendered_transcript_files(item, transcript_json_path)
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
            self.register_asset(
                item["item_id"], "transcript_json", transcript_json_path, {"kind": "transcript_json"},
                published_path=item_paths(self.paths, item["item_id"]).extracted_dir / transcript_json_path.name,
            )
            self.db.set_item_status(item["item_id"], "transcribed", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            logger.info("transcribed %s item_id=%s segments=%s", log_label, item["item_id"], len(segment_rows))
        except Exception as exc:
            self.db.set_item_status(item["item_id"], "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise
