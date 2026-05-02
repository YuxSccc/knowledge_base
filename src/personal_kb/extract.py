from __future__ import annotations

import logging
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .bilibili import BilibiliIngestor
from .config import AppPaths, Settings
from .db import Database
from .documents import LocalDocumentIngestor
from .ingest_common import register_file_asset
from .media_common import MediaItemPipeline
from .normalize import NormalizationService
from .pdf_images import PdfImageExtractionService
from .storage import item_paths, write_json
from .tencent_meeting import TencentMeetingRecordingIngestor
from .transcription import Transcriber
from .utils import utc_now_iso
from .visual_extraction import VideoVisualExtractionService
from .xiaohongshu import XiaohongshuReplayIngestor

logger = logging.getLogger(__name__)

MEDIA_SOURCE_TYPES = {"bilibili_video", "xiaohongshu_live_replay", "tencent_meeting_recording"}
DOCUMENT_SOURCE_TYPES = {"pdf_document", "markdown_document", "text_document", "zsxq_pdf_document", "zsxq_talk"}


class ExtractionService:
    """Rebuild extracted artifacts from already-ingested raw assets.

    This does not call normalize LLM APIs. For videos it regenerates ASR output
    and, when possible, prepares local visual scene-frame/OCR artifacts. Visual
    frame selection and recognition stay in normalize batch stages.
    """

    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.transcriber = Transcriber(settings)
        self.bilibili = BilibiliIngestor(root, paths, settings, db)
        self.documents = LocalDocumentIngestor(root, paths, settings, db)
        self.xiaohongshu = XiaohongshuReplayIngestor(root, paths, settings, db)
        self.tencent_meeting = TencentMeetingRecordingIngestor(root, paths, settings, db)
        self.visual = VideoVisualExtractionService(root=root, paths=paths, settings=settings, db=db)
        self.pdf_images = PdfImageExtractionService(root=root, paths=paths, db=db)
        self.normalizer = NormalizationService(root=root, paths=paths, settings=settings, db=db)

    def extract_items(
        self,
        items: list[dict[str, Any]],
        *,
        force: bool = False,
        workers: int = 1,
        visual: bool = True,
    ) -> list[dict[str, Any]]:
        if workers <= 1 or len(items) <= 1:
            return [self.extract_item(item, force=force, visual=visual) for item in items]

        results: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [
                pool.submit(
                    _extract_item_worker,
                    root=str(self.root),
                    item_id=str(item["item_id"]),
                    force=force,
                    visual=visual,
                )
                for item in items
            ]
            for future in as_completed(futures):
                results.append(future.result())
        return sorted(results, key=lambda row: str(row.get("item_id") or ""))

    def extract_item(self, item: dict[str, Any], *, force: bool = False, visual: bool = True) -> dict[str, Any]:
        item_id = str(item["item_id"])
        item = self.db.get_item(item_id) or item
        source_type = str(item.get("source_type") or "")
        paths = item_paths(self.paths, item_id)
        paths.ensure()

        if force:
            self._clear_extracted(paths.extracted_dir)
            self.normalizer.delete_notes([item_id])

        try:
            if source_type in MEDIA_SOURCE_TYPES:
                result = self._extract_media_item(item, force=force, visual=visual)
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
            if result.get("status") in {"extracted", "transcribed"} and not force:
                self.normalizer.delete_notes([item_id])
            return result
        except Exception as exc:  # noqa: BLE001
            logger.exception("extract failed item_id=%s", item_id)
            self.db.set_item_status(item_id, "failed", utc_now_iso())
            return {
                "item_id": item_id,
                "title": item.get("title"),
                "source_type": source_type,
                "status": "failed",
                "error": str(exc),
            }

    def _extract_media_item(self, item: dict[str, Any], *, force: bool, visual: bool) -> dict[str, Any]:
        item_id = str(item["item_id"])
        source_type = str(item.get("source_type") or "")
        transcript_existed = (item_paths(self.paths, item_id).extracted_dir / "transcript.json").exists()
        if source_type == "bilibili_video":
            raw_audio_path = self._asset_path(item_id, "raw_audio")
            raw_video_path = self._asset_path(item_id, "raw_video")
            media_path = raw_audio_path or raw_video_path
            if media_path is None:
                raise FileNotFoundError(f"missing raw_audio/raw_video asset for {item_id}")
            media = self.bilibili.media
            media.ensure_probe(
                item,
                media_path,
                probe_filename="audio_probe.json" if raw_audio_path else "media_probe.json",
                asset_type="audio_probe" if raw_audio_path else "media_probe",
                log_label="audio" if raw_audio_path else "video",
                validator=self.bilibili._validate_download_duration,
            )
            media.ensure_transcript(item, media_path, log_label="bilibili audio" if raw_audio_path else "bilibili video")
            if visual and raw_video_path is not None:
                visual_result = self.visual.ensure_ocr_artifacts(item, force=force)
            else:
                visual_result = {"status": "skipped_no_raw_video" if raw_video_path is None else "skipped_disabled"}
        else:
            media_path = self._asset_path(item_id, "raw_video")
            if media_path is None:
                raise FileNotFoundError(f"missing raw_video asset for {item_id}")
            media = self._media_pipeline_for_item(item)
            media.ensure_probe(
                item,
                media_path,
                probe_filename="media_probe.json",
                asset_type="media_probe",
                log_label="media",
            )
            media.ensure_transcript(item, media_path, log_label=source_type)
            visual_result = self.visual.ensure_ocr_artifacts(item, force=force) if visual else {"status": "skipped_disabled"}

        refreshed = self.db.get_item(item_id) or item
        visual_changed = visual_result.get("status") == "ocr_ready" and not bool(visual_result.get("cached"))
        changed = force or not transcript_existed or visual_changed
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
            raise FileNotFoundError(f"missing raw_document asset for {item_id}")
        source_text_path = item_paths(self.paths, item_id).extracted_dir / "source_text.json"
        if source_text_path.exists() and not force:
            pdf_images_result = (
                self.pdf_images.ensure_pdf_images(item, raw_path, force=False)
                if raw_path.suffix.lower() == ".pdf"
                else {"status": "skipped_not_pdf"}
            )
            pdf_images_changed = pdf_images_result.get("status") == "ready" and not bool(pdf_images_result.get("cached"))
            return {
                "item_id": item_id,
                "title": item.get("title"),
                "source_type": source_type,
                "status": "extracted" if pdf_images_changed else "skipped",
                "reason": None if pdf_images_changed else "already_extracted",
                "pdf_images": pdf_images_result,
            }

        inspection = self.documents.inspect(raw_path)
        blocks = list(inspection.source_text_payload.get("blocks") or [])
        paths = item_paths(self.paths, item_id)
        paths.extracted_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            **inspection.source_text_payload,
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
        source_text_json = paths.extracted_dir / "source_text.json"
        source_text_md = paths.extracted_dir / "source_text.md"
        source_text_txt = paths.extracted_dir / "source_text.txt"
        write_json(source_text_json, payload)
        source_text_md.write_text(markdown, encoding="utf-8")
        source_text_txt.write_text(inspection.source_text_plain, encoding="utf-8")
        pdf_images_result = (
            self.pdf_images.ensure_pdf_images(item, raw_path, force=force)
            if raw_path.suffix.lower() == ".pdf"
            else {"status": "skipped_not_pdf"}
        )
        register_file_asset(self.db, root=self.root, item_id=item_id, asset_type="source_text_json", path=source_text_json, metadata_json={"kind": "source_text_json"})
        register_file_asset(
            self.db,
            root=self.root,
            item_id=item_id,
            asset_type="source_text_markdown",
            path=source_text_md,
            metadata_json={"kind": "source_text_markdown"},
        )
        register_file_asset(self.db, root=self.root, item_id=item_id, asset_type="source_text_plain", path=source_text_txt, metadata_json={"kind": "source_text_plain"})
        self.db.set_item_status(item_id, "extracted", utc_now_iso())
        return {
            "item_id": item_id,
            "title": item.get("title"),
            "source_type": source_type,
            "status": "extracted",
            "raw_path": str(raw_path),
            "pdf_images": pdf_images_result,
        }

    def _media_pipeline_for_item(self, item: dict[str, Any]) -> MediaItemPipeline:
        source_type = str(item.get("source_type") or "")
        if source_type == "xiaohongshu_live_replay":
            return self.xiaohongshu.media
        if source_type == "tencent_meeting_recording":
            return self.tencent_meeting.media
        if source_type == "bilibili_video":
            return self.bilibili.media
        raise ValueError(f"unsupported media source type: {source_type}")

    def _asset_path(self, item_id: str, asset_type: str) -> Path | None:
        for asset in self.db.get_assets(item_id, asset_type):
            path = self.root / str(asset["rel_path"])
            if path.exists():
                return path
        return None

    def _clear_extracted(self, extracted_dir: Path) -> None:
        if extracted_dir.exists():
            shutil.rmtree(extracted_dir)
        extracted_dir.mkdir(parents=True, exist_ok=True)


def _extract_item_worker(*, root: str, item_id: str, force: bool, visual: bool) -> dict[str, Any]:
    root_path = Path(root)
    paths = AppPaths.from_root(root_path)
    db = Database(paths.meta_db)
    try:
        settings = Settings.from_env(root_path)
        item = db.get_item(item_id)
        if not item:
            return {"item_id": item_id, "status": "failed", "error": "item not found"}
        service = ExtractionService(root=root_path, paths=paths, settings=settings, db=db)
        return service.extract_item(item, force=force, visual=visual)
    finally:
        db.close()
