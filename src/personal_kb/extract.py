from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .bilibili import BilibiliIngestor
from .config import AppPaths, Settings
from .db import Database
from .documents import LocalDocumentIngestor
from .ingest_common import register_file_asset
from .item_cleanup import ItemCleanup, extraction_lock
from .local_video import LocalVideoIngestor
from .media_common import MediaItemPipeline
from .normalize import NormalizationService
from .pdf_images import PdfImageExtractionService
from .retrieval.indexing import IndexService
from .storage import item_paths, rel_path, sha256_file, write_json
from .tencent_meeting import TencentMeetingRecordingIngestor
from .utils import utc_now_iso
from .visual_extraction import VideoVisualExtractionService
from .xiaohongshu import XiaohongshuReplayIngestor
from .youtube import YouTubeIngestor

logger = logging.getLogger(__name__)

MEDIA_SOURCE_TYPES = {"bilibili_video", "local_video", "xiaohongshu_live_replay", "tencent_meeting_recording", "youtube_video"}
DOCUMENT_SOURCE_TYPES = {"pdf_document", "markdown_document", "text_document", "zsxq_pdf_document", "zsxq_talk"}


@dataclass
class _ExtractionStage:
    path: Path
    invalidate_note: bool = True


class ExtractionService:
    """Rebuild extracted artifacts from already-ingested raw assets.

    This does not call normalize LLM APIs. For videos it regenerates ASR output
    and, when possible, prepares local visual scene-frame/OCR artifacts. Visual
    frame selection and recognition stay in normalize batch stages.
    """

    def __init__(
        self, *, root: Path, paths: AppPaths, settings: Settings, db: Database, item_cleanup: ItemCleanup | None = None,
    ) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.bilibili = BilibiliIngestor(root, paths, settings, db)
        self.documents = LocalDocumentIngestor(root, paths, settings, db)
        self.local_video = LocalVideoIngestor(root, paths, settings, db)
        self.xiaohongshu = XiaohongshuReplayIngestor(root, paths, settings, db)
        self.youtube = YouTubeIngestor(root, paths, settings, db)
        self.tencent_meeting = TencentMeetingRecordingIngestor(root, paths, settings, db)
        self.visual = VideoVisualExtractionService(root=root, paths=paths, settings=settings, db=db)
        self.pdf_images = PdfImageExtractionService(root=root, paths=paths, db=db)
        # Standalone extraction has no application to supply these services.
        self.item_cleanup = item_cleanup or ItemCleanup(
            paths, db,
            NormalizationService(root=root, paths=paths, settings=settings, db=db),
            IndexService(paths=paths, settings=settings, db=db),
        )

    def extract_items(
        self,
        items: list[dict[str, Any]],
        *,
        force: bool = False,
        visual: bool = True,
    ) -> list[dict[str, Any]]:
        return [self.extract_item(item, force=force, visual=visual) for item in items]

    def extract_item(self, item: dict[str, Any], *, force: bool = False, visual: bool = True) -> dict[str, Any]:
        item_id = str(item["item_id"])
        with extraction_lock(self.paths, item_id):
            return self._extract_item(item, force=force, visual=visual)

    def item_for_resume(self, item_id: str) -> dict[str, Any] | None:
        """Finish any prior local publication before deciding which stage to run."""
        with extraction_lock(self.paths, item_id):
            item, _ = self._recover_locked(item_id)
            return item

    def _recover_locked(self, item_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        item = self.db.get_item(item_id)
        directory = item_paths(self.paths, item_id).extracted_dir
        if item is None or not directory.with_name(".extract-publish").exists():
            return item, None
        cleanup = self._publish_extraction(item, directory)
        # An unfinished preparation can restore an older item status.
        return self.db.get_item(item_id), cleanup

    def _extract_item(self, item: dict[str, Any], *, force: bool, visual: bool) -> dict[str, Any]:
        item_id = str(item["item_id"])
        paths = item_paths(self.paths, item_id)
        current, recovered_cleanup = self._recover_locked(item_id)
        if current is None:
            return {
                "item_id": item_id,
                "title": item.get("title"),
                "source_type": item.get("source_type"),
                "status": "skipped",
                "reason": "item_deleted",
            }
        item = current
        source_type = str(item.get("source_type") or "")
        paths.ensure()

        has_previous_extraction = any(paths.extracted_dir.iterdir()) or self.db.get_normalized_note(item_id) is not None
        try:
            if source_type in MEDIA_SOURCE_TYPES:
                result = self._extract_media_item(item, paths.extracted_dir, force=force, visual=visual)
            elif source_type in DOCUMENT_SOURCE_TYPES:
                result = self._extract_document_item(item, force=force)
            else:
                result = {
                    "item_id": item_id,
                    "title": item.get("title"),
                    "source_type": source_type,
                    "status": "skipped",
                    "reason": f"unsupported_extract_source_type:{source_type}",
                }
        except Exception as exc:  # noqa: BLE001
            logger.exception("extract failed item_id=%s", item_id)
            if has_previous_extraction:
                self.db.set_item_status(item_id, str(item["status"]), str(item["updated_at"]))
            else:
                self.db.set_item_status(item_id, "failed", utc_now_iso())
            return {
                "item_id": item_id,
                "title": item.get("title"),
                "source_type": source_type,
                "status": "failed",
                "error": str(exc),
            }

        published_cleanup = self._publish_extraction(item, paths.extracted_dir)
        cleanup = published_cleanup or recovered_cleanup or self.item_cleanup.retry_pending_index_cleanup([item])
        if cleanup:
            result["index_cleanup"] = cleanup
        return result

    def raw_media_paths(self, item: dict[str, Any]) -> tuple[Path | None, Path | None]:
        """Return the registered video and legacy Bilibili audio still available on disk."""
        item_id = str(item["item_id"])
        video = self._asset_path(item_id, "raw_video")
        audio = self._asset_path(item_id, "raw_audio") if item["source_type"] == "bilibili_video" else None
        return video, audio

    def _extract_media_item(
        self, item: dict[str, Any], extracted_dir: Path, *, force: bool, visual: bool
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        source_type = str(item.get("source_type") or "")
        raw_video_path, raw_audio_path = self.raw_media_paths(item)
        media_path = raw_audio_path or raw_video_path
        if media_path is None:
            required_assets = "raw_audio/raw_video" if source_type == "bilibili_video" else "raw_video"
            hint = {
                "local_video": " Restore the original video or upload it again in Add.",
                "tencent_meeting_recording": " Supply a fresh Tencent Meeting cURL request in Add.",
            }.get(source_type, "")
            raise FileNotFoundError(f"missing {required_assets} asset for {item_id}.{hint}")

        media = self.media_pipeline_for_item(item)
        media_kind = "audio" if raw_audio_path else "video"
        is_bilibili = source_type == "bilibili_video"
        log_label = f"bilibili {media_kind}" if is_bilibili else source_type
        media.ensure_probe(
            item,
            media_path,
            probe_filename="audio_probe.json" if raw_audio_path else "media_probe.json",
            asset_type="audio_probe" if raw_audio_path else "media_probe",
            log_label=media_kind if is_bilibili else "media",
            validator=self.bilibili._validate_download_duration if is_bilibili else None,
        )

        transcript_current = not force and self._transcript_is_current(extracted_dir, media_path)
        if raw_video_path is None:
            visual_result = {"status": "skipped_no_raw_video"}
        elif not visual or not self.settings.visual_enabled:
            visual_result = {"status": "skipped_disabled"}
        elif not force:
            visual_result = self.visual.cached_ocr_artifacts(item_id, raw_video_path)
        else:
            visual_result = None

        rendered_filenames = ("transcript.md", "transcript_sparse.md", "transcript.txt")
        complete_transcript = transcript_current and all(
            (extracted_dir / filename).is_file() for filename in rendered_filenames
        )
        if complete_transcript and visual_result is not None:
            media.ensure_transcript(item, media_path, log_label=log_label)
        else:
            with self._stage_extraction(
                item_id, extracted_dir, force=force, replace_visual=visual_result is None
            ) as staged:
                if not transcript_current:
                    for filename in ("transcript.json", *rendered_filenames):
                        (staged.path / filename).unlink(missing_ok=True)
                media.ensure_transcript(item, media_path, log_label=log_label, extracted_dir=staged.path)
                if visual_result is None:
                    visual_result = self.visual.ensure_ocr_artifacts(item, force=force, extracted_dir=staged.path)
                visual_changed = visual_result.get("status") == "ocr_ready" and not bool(visual_result.get("cached"))
                staged.invalidate_note = not transcript_current or visual_changed

        refreshed = self.db.get_item(item_id) or item
        visual_changed = visual_result.get("status") == "ocr_ready" and not bool(visual_result.get("cached"))
        changed = not transcript_current or visual_changed
        return {
            "item_id": item_id,
            "title": refreshed.get("title"),
            "source_type": source_type,
            "status": "transcribed" if changed else "skipped",
            "reason": None if changed else "already_extracted",
            "raw_path": str(media_path),
            "visual": visual_result,
        }

    def _extract_document_item(self, item: dict[str, Any], *, force: bool) -> dict[str, Any]:
        item_id = str(item["item_id"])
        source_type = str(item.get("source_type") or "")
        raw_path = self._asset_path(item_id, "raw_document")
        if raw_path is None:
            raise FileNotFoundError(f"missing raw_document asset for {item_id}. Restore the original document.")
        extracted_dir = item_paths(self.paths, item_id).extracted_dir
        raw_hash = sha256_file(raw_path)
        cached = not force and self._document_is_current(item_id, extracted_dir, raw_path, raw_hash)
        is_pdf = raw_path.suffix.lower() == ".pdf"
        pdf_manifest = extracted_dir / "pdf_images" / "manifest.json"
        if cached and (not is_pdf or self.pdf_images._is_cache_current(pdf_manifest, raw_hash)):
            return {
                "item_id": item_id,
                "title": item.get("title"),
                "source_type": source_type,
                "status": "skipped",
                "reason": "already_extracted",
                "pdf_images": self.pdf_images.ensure_pdf_images(item, raw_path) if is_pdf else {"status": "skipped_not_pdf"},
            }
        with self._stage_extraction(item_id, extracted_dir, force=force) as staged:
            if cached:
                return {
                    "item_id": item_id,
                    "title": item.get("title"),
                    "source_type": source_type,
                    "status": "extracted",
                    "raw_path": str(raw_path),
                    "pdf_images": self.pdf_images.ensure_pdf_images(item, raw_path, extracted_dir=staged.path),
                }
            return self._rebuild_document(item, raw_path, raw_hash, staged.path, force=force)

    def _rebuild_document(
        self, item: dict[str, Any], raw_path: Path, raw_hash: str, extracted_dir: Path, *, force: bool
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        source_type = str(item.get("source_type") or "")
        inspection = self.documents.inspect(raw_path)
        blocks = list(inspection.source_text_payload.get("blocks") or [])
        published_dir = item_paths(self.paths, item_id).extracted_dir
        payload = {
            **inspection.source_text_payload,
            "source_sha256": raw_hash,
            "source_type": source_type,
            "source_url": item.get("source_url"),
            "title": item.get("title"),
            "creator_name": item.get("creator_name"),
            "published_at": item.get("source_published_at"),
        }
        markdown = self.documents._render_markdown(
            title=str(item.get("title") or inspection.title),
            source_type=source_type,
            source_ref=str(item.get("source_url") or raw_path),
            creator_name=item.get("creator_name"),
            published_at=str(item.get("source_published_at") or inspection.published_at_iso),
            blocks=blocks,
        )
        source_text_json = extracted_dir / "source_text.json"
        source_text_md = extracted_dir / "source_text.md"
        source_text_txt = extracted_dir / "source_text.txt"
        write_json(source_text_json, payload)
        source_text_md.write_text(markdown, encoding="utf-8")
        source_text_txt.write_text(inspection.source_text_plain, encoding="utf-8")
        pdf_images_result = (
            self.pdf_images.ensure_pdf_images(item, raw_path, force=force, extracted_dir=extracted_dir)
            if raw_path.suffix.lower() == ".pdf"
            else {"status": "skipped_not_pdf"}
        )
        for asset_type, path in (
            ("source_text_json", source_text_json),
            ("source_text_markdown", source_text_md),
            ("source_text_plain", source_text_txt),
        ):
            register_file_asset(
                self.db, root=self.root, item_id=item_id, asset_type=asset_type, path=path,
                metadata_json={"kind": asset_type}, published_path=published_dir / path.name,
            )
        self.db.set_item_status(item_id, "extracted", utc_now_iso())
        return {
            "item_id": item_id,
            "title": item.get("title"),
            "source_type": source_type,
            "status": "extracted",
            "raw_path": str(raw_path),
            "pdf_images": pdf_images_result,
        }

    def saved_transcript_path(self, item: dict[str, Any]) -> Path | None:
        if item.get("source_type") not in MEDIA_SOURCE_TYPES:
            return None
        path = item_paths(self.paths, str(item["item_id"])).extracted_dir / "transcript.json"
        return path if path.is_file() else None

    def media_pipeline_for_item(self, item: dict[str, Any]) -> MediaItemPipeline:
        source_type = str(item.get("source_type") or "")
        if source_type == "xiaohongshu_live_replay":
            return self.xiaohongshu.media
        if source_type == "tencent_meeting_recording":
            return self.tencent_meeting.media
        if source_type == "local_video":
            return self.local_video.media
        if source_type == "youtube_video":
            return self.youtube.media
        if source_type == "bilibili_video":
            return self.bilibili.media
        raise ValueError(f"unsupported media source type: {source_type}")

    def _asset_path(self, item_id: str, asset_type: str) -> Path | None:
        for asset in self.db.get_assets(item_id, asset_type):
            path = self.root / str(asset["rel_path"])
            if path.is_file():
                return path
        return None

    def _document_is_current(self, item_id: str, extracted_dir: Path, raw_path: Path, raw_hash: str) -> bool:
        for suffix in ("json", "md", "txt"):
            if not (extracted_dir / f"source_text.{suffix}").is_file():
                return False
        try:
            source_text = json.loads((extracted_dir / "source_text.json").read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return False
        if not isinstance(source_text, dict) or not isinstance(source_text.get("blocks"), list):
            return False
        recorded_hash = source_text.get("source_sha256")
        if recorded_hash is None:
            # Ingested and older extracts can use the recorded raw asset hash.
            raw_rel_path = rel_path(self.root, raw_path)
            recorded_hash = next(
                (row["sha256"] for row in self.db.get_assets(item_id, "raw_document") if row["rel_path"] == raw_rel_path),
                None,
            )
        return recorded_hash == raw_hash

    def _transcript_is_current(self, extracted_dir: Path, media_path: Path) -> bool:
        transcript = extracted_dir / "transcript.json"
        if not transcript.exists():
            return False
        if transcript.stat().st_mtime_ns >= media_path.stat().st_mtime_ns:
            try:
                payload = json.loads(transcript.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                payload = None
            if isinstance(payload, dict) and isinstance(payload.get("segments"), list):
                return True
        return False

    @contextmanager
    def _stage_extraction(
        self, item_id: str, extracted_dir: Path, *, force: bool, replace_visual: bool = False
    ) -> Iterator[_ExtractionStage]:
        work_dir = extracted_dir.with_name(".extract-publish")
        work_dir.mkdir()
        stage = _ExtractionStage(work_dir / "staged")
        try:
            if force:
                stage.path.mkdir()
            else:
                ignore = shutil.ignore_patterns("visual") if replace_visual else None
                shutil.copytree(extracted_dir, stage.path, ignore=ignore)
            # Checkpoint only the rows changed during extraction. ASR and PDF
            # processing can take minutes and should leave SQLite writable.
            extracted_rel_path = rel_path(self.root, extracted_dir)
            snapshot = self.db.snapshot_extraction(item_id, extracted_rel_path)
            write_json(work_dir / "before.json", snapshot)
            yield stage
            write_json(work_dir / "ready.json", {"invalidate_note": stage.invalidate_note})
        except BaseException:
            if not (work_dir / "ready.json").exists():
                self._discard_extraction_preparation(item_id, extracted_dir, work_dir)
            raise

    def _discard_extraction_preparation(self, item_id: str, extracted_dir: Path, work_dir: Path) -> None:
        checkpoint = work_dir / "before.json"
        if checkpoint.is_file():
            snapshot = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.db.restore_extraction(item_id, rel_path(self.root, extracted_dir), snapshot)
            checkpoint.unlink()
        shutil.rmtree(work_dir)

    def _publish_extraction(self, item: dict[str, Any], extracted_dir: Path) -> dict[str, Any] | None:
        work_dir = extracted_dir.with_name(".extract-publish")
        if not work_dir.exists():
            return None
        item_id = str(item["item_id"])
        pending = work_dir / "ready.json"
        if not pending.exists():
            self._discard_extraction_preparation(item_id, extracted_dir, work_dir)
            return None

        staged = work_dir / "staged"
        previous = work_dir / "previous"
        invalidate_note = json.loads(pending.read_text(encoding="utf-8"))["invalidate_note"]
        if staged.exists():
            if invalidate_note:
                self.item_cleanup.queue_before_publish(item_id)
            if extracted_dir.exists():
                extracted_dir.rename(previous)
            try:
                staged.rename(extracted_dir)
            except OSError:
                if not extracted_dir.exists() and previous.exists():
                    previous.rename(extracted_dir)
                raise
        if not extracted_dir.is_dir():
            raise FileNotFoundError(f"missing published extraction for {item_id}")

        extracted_rel_path = rel_path(self.root, extracted_dir)
        self.db.delete_assets(
            asset["asset_id"]
            for asset in self.db.get_assets(item_id)
            if str(asset["rel_path"]).startswith(f"{extracted_rel_path}/")
            and not (self.root / str(asset["rel_path"])).exists()
        )
        if invalidate_note:
            self.item_cleanup.remove_local_notes([item_id], after_extraction=True)
        # Once local invalidation commits, the SQLite queue owns index retries.
        # Discard the rollback checkpoint before removing the publication marker.
        (work_dir / "before.json").unlink(missing_ok=True)
        pending.unlink()
        shutil.rmtree(work_dir)
        return self.item_cleanup.retry_pending_index_cleanup([item]) if invalidate_note else None
