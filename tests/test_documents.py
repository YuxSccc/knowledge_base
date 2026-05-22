from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pypdf import PdfWriter

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.documents import LocalDocumentIngestor, LocalDocumentUserMeta


def test_pdf_inspection_prefers_pdf_creation_date_over_file_mtime(tmp_path: Path) -> None:
    pdf_path = tmp_path / "report.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.add_metadata({"/CreationDate": "D:20260521122011Z", "/Author": "system_preview", "/Title": "Parsed Report Title"})
    with pdf_path.open("wb") as handle:
        writer.write(handle)

    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        ingestor = LocalDocumentIngestor(tmp_path, paths, Settings.from_mapping(tmp_path, {}), db)
        inspection = ingestor.inspect(pdf_path)
    finally:
        db.close()

    expected = datetime(2026, 5, 21, 12, 20, 11, tzinfo=timezone.utc).astimezone().isoformat()
    assert inspection.published_at_iso == expected
    assert inspection.published_at_raw == "D:20260521122011Z"
    assert inspection.creator_name is None
    assert inspection.title == "Parsed Report Title"
    assert inspection.source_native["pdf_metadata"]["CreationDate"] == "D:20260521122011Z"


def test_local_document_user_meta_overrides_upload_time_and_creator(tmp_path: Path) -> None:
    pdf_path = tmp_path / "random-name.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.add_metadata({"/CreationDate": "D:20200101000000Z", "/Title": "Document Metadata Title"})
    with pdf_path.open("wb") as handle:
        writer.write(handle)

    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        ingestor = LocalDocumentIngestor(tmp_path, paths, Settings.from_mapping(tmp_path, {}), db)
        result = ingestor.add(
            pdf_path,
            user_meta=LocalDocumentUserMeta(
                creator_name="Research Desk",
                organization_name="Research Org",
                published_at_iso="2026-05-22T10:00:00+00:00",
                published_at_raw="web_upload:2026-05-22T10:00:00+00:00",
            ),
        )[0]
        item = db.get_item(str(result["item_id"]))
    finally:
        db.close()

    assert item is not None
    assert item["title"] == "Document Metadata Title"
    assert item["creator_name"] == "Research Desk"
    assert item["source_published_at"] == "2026-05-22T10:00:00+00:00"
    assert item["source_published_at_raw"] == "web_upload:2026-05-22T10:00:00+00:00"
    assert item["source_native"]["organization_name"] == "Research Org"
    assert item["source_native"]["title_mode"] == "parsed"


def test_local_document_user_meta_can_use_filename_title(tmp_path: Path) -> None:
    pdf_path = tmp_path / "random-name.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.add_metadata({"/Title": "Document Metadata Title"})
    with pdf_path.open("wb") as handle:
        writer.write(handle)

    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    db = Database(paths.meta_db)
    try:
        ingestor = LocalDocumentIngestor(tmp_path, paths, Settings.from_mapping(tmp_path, {}), db)
        result = ingestor.add(pdf_path, user_meta=LocalDocumentUserMeta(title_mode="filename"))[0]
        item = db.get_item(str(result["item_id"]))
    finally:
        db.close()

    assert item is not None
    assert item["title"] == "random-name"
    assert item["source_native"]["title_mode"] == "filename"
    assert item["source_native"]["parsed_title"] == "Document Metadata Title"
    assert item["source_native"]["filename_title"] == "random-name"
