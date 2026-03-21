from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from faster_whisper import WhisperModel

from .config import Settings
from .utils import format_hms

logger = logging.getLogger(__name__)


class Transcriber:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._model: WhisperModel | None = None

    @property
    def model(self) -> WhisperModel:
        if self._model is None:
            logger.info(
                "loading faster-whisper model model=%s device=%s compute_type=%s",
                self.settings.asr_model,
                self.settings.asr_device,
                self.settings.asr_compute_type,
            )
            self._model = WhisperModel(
                self.settings.asr_model,
                device=self.settings.asr_device,
                compute_type=self.settings.asr_compute_type,
            )
        return self._model

    def transcribe(self, audio_path: Path) -> dict[str, Any]:
        logger.info("starting ASR for %s", audio_path)
        segments_iter, info = self.model.transcribe(
            str(audio_path),
            beam_size=self.settings.asr_beam_size,
            vad_filter=self.settings.asr_vad_filter,
        )
        segments = []
        for index, segment in enumerate(segments_iter):
            segments.append(
                {
                    "segment_index": index,
                    "start": segment.start,
                    "end": segment.end,
                    "text": segment.text.strip(),
                    "avg_logprob": getattr(segment, "avg_logprob", None),
                    "compression_ratio": getattr(segment, "compression_ratio", None),
                    "no_speech_prob": getattr(segment, "no_speech_prob", None),
                }
            )

        logger.info(
            "finished ASR language=%s segments=%s duration=%s",
            getattr(info, "language", None),
            len(segments),
            getattr(info, "duration", None),
        )
        return {
            "language": info.language,
            "language_probability": getattr(info, "language_probability", None),
            "duration": getattr(info, "duration", None),
            "duration_after_vad": getattr(info, "duration_after_vad", None),
            "all_language_probs": getattr(info, "all_language_probs", None),
            "segments": segments,
            "model": self.settings.asr_model,
            "device": self.settings.asr_device,
            "compute_type": self.settings.asr_compute_type,
            "beam_size": self.settings.asr_beam_size,
            "vad_filter": self.settings.asr_vad_filter,
        }

    @staticmethod
    def render_markdown(item: dict[str, Any], creator_name: str | None, transcript: dict[str, Any]) -> str:
        lines = [
            f"# {item['title']}",
            "",
            f"- Source: {item['source_type']}",
            f"- Source URL: {item['source_url']}",
            f"- Creator: {creator_name or 'Unknown'}",
            f"- Published At: {item['source_published_at_raw']}",
            f"- Item ID: {item['item_id']}",
            f"- Model: {transcript['model']}",
            f"- Language: {transcript.get('language') or 'unknown'}",
        ]
        if transcript.get("duration"):
            lines.append(f"- Duration: {format_hms(transcript['duration'])}")
        lines.extend(["", "## Transcript", ""])
        for segment in transcript["segments"]:
            text = segment["text"].strip()
            if not text:
                continue
            timestamp = format_hms(segment["start"])
            lines.append(f"[{timestamp}] {text}")
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def render_sparse_markdown(
        item: dict[str, Any],
        creator_name: str | None,
        transcript: dict[str, Any],
        interval_seconds: int,
    ) -> str:
        lines = [
            f"# {item['title']}",
            "",
            f"- Source: {item['source_type']}",
            f"- Source URL: {item['source_url']}",
            f"- Creator: {creator_name or 'Unknown'}",
            f"- Published At: {item['source_published_at_raw']}",
            f"- Item ID: {item['item_id']}",
            f"- Model: {transcript['model']}",
            f"- Language: {transcript.get('language') or 'unknown'}",
            f"- Timestamp Interval: {interval_seconds}s",
        ]
        if transcript.get("duration"):
            lines.append(f"- Duration: {format_hms(transcript['duration'])}")
        lines.extend(["", "## Transcript", ""])

        bucket_start = None
        bucket_texts: list[str] = []
        for segment in transcript["segments"]:
            text = segment["text"].strip()
            if not text:
                continue
            segment_bucket = int(segment["start"] // interval_seconds) * interval_seconds
            if bucket_start is None:
                bucket_start = segment_bucket
            if segment_bucket != bucket_start and bucket_texts:
                lines.append(f"[{format_hms(bucket_start)}] {' '.join(bucket_texts)}")
                bucket_start = segment_bucket
                bucket_texts = []
            bucket_texts.append(text)
        if bucket_start is not None and bucket_texts:
            lines.append(f"[{format_hms(bucket_start)}] {' '.join(bucket_texts)}")
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def render_plain_text(item: dict[str, Any], creator_name: str | None, transcript: dict[str, Any]) -> str:
        lines = [
            f"Title: {item['title']}",
            f"Creator: {creator_name or 'Unknown'}",
            f"Published At: {item['source_published_at_raw']}",
            f"Source URL: {item['source_url']}",
            "",
        ]
        for segment in transcript["segments"]:
            text = segment["text"].strip()
            if text:
                lines.append(text)
        lines.append("")
        return "\n".join(lines)
