from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pdfplumber
from pypdf import PdfReader

from .config import AppPaths, Settings
from .db import Database
from .ingest_common import (
    build_creator_native,
    build_source_native,
    is_ready_item_status,
    register_file_asset,
    upsert_creator_record,
)
from .storage import item_paths, sha256_file, stable_id, write_json
from .utils import utc_now_iso

logger = logging.getLogger(__name__)

SUPPORTED_DOCUMENT_SUFFIXES = {".pdf", ".md", ".markdown", ".txt"}


@dataclass
class LocalDocumentInspection:
    source_path: Path
    source_url: str
    source_type: str
    canonical_key: str
    title: str
    creator_name: str | None
    published_at_raw: str
    published_at_iso: str
    source_timezone: str | None
    raw_filename: str
    group_key: str | None
    group_title: str | None
    source_native: dict[str, Any]
    source_text_payload: dict[str, Any]
    source_text_markdown: str
    source_text_plain: str


def is_supported_document_path(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_DOCUMENT_SUFFIXES


class LocalDocumentIngestor:
    def __init__(self, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db

    def add(self, path: Path) -> list[dict[str, Any]]:
        resolved = path.expanduser().resolve()
        if not is_supported_document_path(resolved):
            raise ValueError(f"unsupported local document path: {resolved}")
        inspection = self.inspect(resolved)
        existing = self.db.get_item_by_key(inspection.canonical_key)
        if existing:
            item = self.db.get_item(existing["item_id"])
            if item and is_ready_item_status(item.get("status")):
                logger.info("reusing existing local document item_id=%s path=%s", item["item_id"], resolved)
                return [
                    {
                        "item_id": item["item_id"],
                        "title": item["title"],
                        "status": "skipped",
                        "reason": "already_ingested",
                        "source_url": item["source_url"],
                        "group_key": item["group_key"],
                    }
                ]
        creator_id = self._upsert_creator(inspection)
        result = self._ingest_document(inspection, creator_id)
        return [result]

    def add_remote_pdf(
        self,
        path: Path,
        *,
        source_type: str,
        canonical_key: str,
        source_url: str,
        title: str | None,
        creator_name: str | None,
        published_at_iso: str,
        published_at_raw: str,
        source_timezone: str | None,
        source_native: dict[str, Any],
        group_key: str | None = None,
        group_title: str | None = None,
        raw_filename: str | None = None,
    ) -> list[dict[str, Any]]:
        resolved = path.expanduser().resolve()
        base = self._inspect_pdf(resolved)
        blocks = list(base.source_text_payload.get("blocks") or [])
        final_title = title or base.title or resolved.stem
        inspection = LocalDocumentInspection(
            source_path=resolved,
            source_url=source_url,
            source_type=source_type,
            canonical_key=canonical_key,
            title=final_title,
            creator_name=creator_name,
            published_at_raw=published_at_raw,
            published_at_iso=published_at_iso,
            source_timezone=source_timezone,
            raw_filename=raw_filename or f"source{resolved.suffix.lower()}",
            group_key=group_key,
            group_title=group_title or final_title,
            source_native={**base.source_native, **source_native},
            source_text_payload={
                **base.source_text_payload,
                "source_type": source_type,
                "source_url": source_url,
                "title": final_title,
                "creator_name": creator_name,
                "published_at": published_at_iso,
            },
            source_text_markdown=self._render_markdown(
                title=final_title,
                source_type=source_type,
                source_ref=source_url,
                creator_name=creator_name,
                published_at=published_at_iso,
                blocks=blocks,
            ),
            source_text_plain=base.source_text_plain,
        )
        creator_id = self._upsert_creator(inspection)
        return [self._ingest_document(inspection, creator_id)]

    def add_remote_text(
        self,
        *,
        source_type: str,
        canonical_key: str,
        source_url: str,
        title: str,
        creator_name: str | None,
        published_at_iso: str,
        published_at_raw: str,
        source_timezone: str | None,
        source_native: dict[str, Any],
        text: str,
        group_key: str | None = None,
        group_title: str | None = None,
        raw_filename: str = "source.txt",
    ) -> list[dict[str, Any]]:
        body = text.strip()
        blocks: list[dict[str, Any]] = []
        if body:
            blocks.append({"index": 0, "label": "Document", "text": body, "metadata": {}})
        inspection = LocalDocumentInspection(
            source_path=self.root / "__virtual__" / raw_filename,
            source_url=source_url,
            source_type=source_type,
            canonical_key=canonical_key,
            title=title,
            creator_name=creator_name,
            published_at_raw=published_at_raw,
            published_at_iso=published_at_iso,
            source_timezone=source_timezone,
            raw_filename=raw_filename,
            group_key=group_key,
            group_title=group_title or title,
            source_native=source_native,
            source_text_payload={
                "source_type": source_type,
                "source_url": source_url,
                "title": title,
                "creator_name": creator_name,
                "published_at": published_at_iso,
                "blocks": blocks,
            },
            source_text_markdown=self._render_markdown(
                title=title,
                source_type=source_type,
                source_ref=source_url,
                creator_name=creator_name,
                published_at=published_at_iso,
                blocks=blocks,
            ),
            source_text_plain=self._render_plain_text(blocks),
        )
        creator_id = self._upsert_creator(inspection)
        return [self._ingest_document(inspection, creator_id, raw_text_override=body)]

    def inspect(self, path: Path) -> LocalDocumentInspection:
        resolved = path.expanduser().resolve()
        suffix = resolved.suffix.lower()
        if suffix == ".pdf":
            return self._inspect_pdf(resolved)
        if suffix in {".md", ".markdown"}:
            return self._inspect_text_document(resolved, source_type="markdown_document")
        if suffix == ".txt":
            return self._inspect_text_document(resolved, source_type="text_document")
        raise ValueError(f"unsupported local document suffix: {resolved.suffix}")

    def canonical_key_for_path(self, path: Path) -> str | None:
        resolved = path.expanduser().resolve()
        if not is_supported_document_path(resolved):
            return None
        return f"local_document:sha256:{sha256_file(resolved)}"

    def _inspect_pdf(self, path: Path) -> LocalDocumentInspection:
        file_hash = sha256_file(path)
        reader = PdfReader(str(path))
        title = path.stem
        creator_name = None
        published_dt, published_at_raw = self._choose_published_at(raw_candidates=[], file_path=path)
        blocks: list[dict[str, Any]] = []
        with pdfplumber.open(str(path)) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                text = _clean_extracted_text(page.extract_text() or "")
                if not text:
                    continue
                blocks.append(
                    {
                        "index": len(blocks),
                        "label": f"Page {page_number}",
                        "text": text,
                        "metadata": {
                            "page_number": page_number,
                            "images_count": len(page.images),
                        },
                    }
                )
        markdown_text = self._render_markdown(
            title=title,
            source_type="pdf_document",
            source_ref=str(path),
            creator_name=creator_name,
            published_at=published_dt.isoformat(),
            blocks=blocks,
        )
        plain_text = self._render_plain_text(blocks)
        return LocalDocumentInspection(
            source_path=path,
            source_url=str(path),
            source_type="pdf_document",
            canonical_key=f"local_document:sha256:{file_hash}",
            title=title,
            creator_name=creator_name,
            published_at_raw=published_at_raw,
            published_at_iso=published_dt.isoformat(),
            source_timezone=published_dt.isoformat()[-6:],
            raw_filename=f"source{path.suffix.lower()}",
            group_key=f"local_document:sha256:{file_hash}",
            group_title=title,
            source_native=build_source_native(
                "local_document",
                extra={
                    "sha256": file_hash,
                    "original_path": str(path),
                    "filename": path.name,
                    "page_count": len(reader.pages),
                },
            ),
            source_text_payload={
                "source_type": "pdf_document",
                "source_url": str(path),
                "title": title,
                "creator_name": creator_name,
                "published_at": published_dt.isoformat(),
                "blocks": blocks,
            },
            source_text_markdown=markdown_text,
            source_text_plain=plain_text,
        )

    def _inspect_text_document(self, path: Path, *, source_type: str) -> LocalDocumentInspection:
        file_hash = sha256_file(path)
        raw_text = path.read_text(encoding="utf-8")
        title = self._extract_text_title(path, raw_text)
        published_dt, published_at_raw = self._choose_published_at(raw_candidates=[], file_path=path)
        body = raw_text.strip()
        blocks = []
        if body:
            blocks.append(
                {
                    "index": 0,
                    "label": "Document",
                    "text": body,
                    "metadata": {},
                }
            )
        markdown_text = self._render_markdown(
            title=title,
            source_type=source_type,
            source_ref=str(path),
            creator_name=None,
            published_at=published_dt.isoformat(),
            blocks=blocks,
        )
        plain_text = self._render_plain_text(blocks)
        return LocalDocumentInspection(
            source_path=path,
            source_url=str(path),
            source_type=source_type,
            canonical_key=f"local_document:sha256:{file_hash}",
            title=title,
            creator_name=None,
            published_at_raw=published_at_raw,
            published_at_iso=published_dt.isoformat(),
            source_timezone=published_dt.isoformat()[-6:],
            raw_filename=f"source{path.suffix.lower()}",
            group_key=f"local_document:sha256:{file_hash}",
            group_title=title,
            source_native=build_source_native(
                "local_document",
                extra={
                    "sha256": file_hash,
                    "original_path": str(path),
                    "filename": path.name,
                },
            ),
            source_text_payload={
                "source_type": source_type,
                "source_url": str(path),
                "title": title,
                "creator_name": None,
                "published_at": published_dt.isoformat(),
                "blocks": blocks,
            },
            source_text_markdown=markdown_text,
            source_text_plain=plain_text,
        )

    def _ingest_document(
        self,
        inspection: LocalDocumentInspection,
        creator_id: str | None,
        *,
        raw_text_override: str | None = None,
    ) -> dict[str, Any]:
        existing = self.db.get_item_by_key(inspection.canonical_key)
        item_id = existing["item_id"] if existing else stable_id("item", inspection.canonical_key)
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        now = utc_now_iso()
        self.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": inspection.source_type,
                "canonical_key": inspection.canonical_key,
                "source_url": inspection.source_url,
                "title": inspection.title,
                "creator_id": creator_id,
                "source_published_at": inspection.published_at_iso,
                "source_published_at_raw": inspection.published_at_raw,
                "source_timezone": inspection.source_timezone,
                "ingested_at": existing["ingested_at"] if existing else now,
                "group_key": inspection.group_key or inspection.canonical_key,
                "group_title": inspection.group_title or inspection.title,
                "sequence_no": 1,
                "variant_label": None,
                "source_native": inspection.source_native,
                "status": existing["status"] if existing else "pending",
                "updated_at": now,
            }
        )
        run_id = stable_id("run", f"{item_id}:extract:{utc_now_iso()}")
        self.db.create_run(
            {
                "run_id": run_id,
                "item_id": item_id,
                "stage": "extract",
                "tool_name": inspection.source_type,
                "tool_version": None,
                "tool_config_json": {"source_path": str(inspection.source_path)},
                "status": "running",
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error_text": None,
            }
        )
        try:
            raw_target = paths.raw_dir / inspection.raw_filename
            raw_target.parent.mkdir(parents=True, exist_ok=True)
            if raw_text_override is None:
                shutil.copy2(inspection.source_path, raw_target)
            else:
                raw_target.write_text(raw_text_override, encoding="utf-8")
            metadata_target = paths.raw_dir / "source_metadata.json"
            source_metadata = {
                "source_type": inspection.source_type,
                "source_url": inspection.source_url,
                "source_native": inspection.source_native,
            }
            write_json(metadata_target, source_metadata)

            source_text_json = paths.extracted_dir / "source_text.json"
            source_text_md = paths.extracted_dir / "source_text.md"
            source_text_txt = paths.extracted_dir / "source_text.txt"
            write_json(source_text_json, inspection.source_text_payload)
            source_text_md.write_text(inspection.source_text_markdown, encoding="utf-8")
            source_text_txt.write_text(inspection.source_text_plain, encoding="utf-8")

            self._register_file_asset(item_id, "raw_document", raw_target, {"kind": "document"})
            self._register_file_asset(item_id, "raw_metadata", metadata_target, {"kind": "metadata"})
            self._register_file_asset(item_id, "source_text_json", source_text_json, {"kind": "source_text_json"})
            self._register_file_asset(item_id, "source_text_markdown", source_text_md, {"kind": "source_text_markdown"})
            self._register_file_asset(item_id, "source_text_plain", source_text_txt, {"kind": "source_text_plain"})

            self.db.set_item_status(item_id, "extracted", utc_now_iso())
            self.db.finish_run(run_id, "succeeded", utc_now_iso())
            item = self.db.get_item(item_id)
            return {
                "item_id": item_id,
                "title": item["title"] if item else inspection.title,
                "status": "extracted",
                "source_url": inspection.source_url,
                "group_key": inspection.group_key or inspection.canonical_key,
            }
        except Exception as exc:
            self.db.set_item_status(item_id, "failed", utc_now_iso())
            self.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
            raise

    def _upsert_creator(self, inspection: LocalDocumentInspection) -> str | None:
        if not inspection.creator_name:
            return None
        platform = str(inspection.source_native.get("platform") or "local_document")
        creator_key = f"{platform}:creator:{inspection.creator_name}"
        organization_name = str(inspection.source_native.get("organization_name") or "").strip() or None
        organization_aliases = inspection.source_native.get("organization_aliases") or []
        return upsert_creator_record(
            self.db,
            creator_key=creator_key,
            source_type=f"{platform}_creator",
            display_name=inspection.creator_name,
            source_url=None,
            source_native=build_creator_native(
                platform,
                display_name=inspection.creator_name,
                organization_name=organization_name,
                organization_aliases=organization_aliases,
            ),
        )

    def _register_file_asset(self, item_id: str, asset_type: str, path: Path, metadata_json: dict[str, Any]) -> None:
        register_file_asset(
            self.db,
            root=self.root,
            item_id=item_id,
            asset_type=asset_type,
            path=path,
            metadata_json=metadata_json,
            asset_id_length=24,
        )

    def _choose_published_at(self, *, raw_candidates: list[Any], file_path: Path) -> tuple[datetime, str]:
        for raw_value in raw_candidates:
            parsed = _parse_pdf_datetime(raw_value)
            if parsed is not None:
                return parsed, str(raw_value)
        modified = datetime.fromtimestamp(file_path.stat().st_mtime).astimezone()
        return modified, modified.isoformat()

    def _extract_text_title(self, path: Path, raw_text: str) -> str:
        if path.suffix.lower() in {".md", ".markdown"}:
            for line in raw_text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    candidate = stripped.lstrip("#").strip()
                    if candidate:
                        return candidate
        return path.stem

    def _render_markdown(
        self,
        *,
        title: str,
        source_type: str,
        source_ref: str,
        creator_name: str | None,
        published_at: str,
        blocks: list[dict[str, Any]],
    ) -> str:
        lines = [
            f"# {title}",
            "",
            f"- Source: {source_type}",
            f"- Source Ref: {source_ref}",
            f"- Published At: {published_at}",
        ]
        if creator_name:
            lines.append(f"- Creator: {creator_name}")
        lines.extend(["", "## Content", ""])
        for block in blocks:
            lines.append(f"### {block['label']}")
            lines.append(block["text"])
            lines.append("")
        return "\n".join(lines).strip() + "\n"

    def _render_plain_text(self, blocks: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for block in blocks:
            lines.append(f"[{block['label']}]")
            lines.append(block["text"])
            lines.append("")
        return "\n".join(lines).strip() + "\n"


def _parse_pdf_datetime(raw_value: Any) -> datetime | None:
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    if not value:
        return None
    match = re.match(
        r"^D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([Zz]|[+\-]\d{2}'?\d{2}'?)?$",
        value,
    )
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2) or 1)
    day = int(match.group(3) or 1)
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    second = int(match.group(6) or 0)
    dt = datetime(year, month, day, hour, minute, second).astimezone()
    return dt


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _clean_extracted_text(value: str) -> str:
    lines = [re.sub(r"\s+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line).strip()
