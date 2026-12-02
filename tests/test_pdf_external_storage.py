import json
from pathlib import Path

import fitz
import pytest

from personal_kb.app import KnowledgeBaseApp


@pytest.mark.parametrize("with_image", [False, True])
def test_pdf_extraction_preserves_managed_paths_on_external_disk(tmp_path, with_image):
    root = tmp_path / "project"
    disk = tmp_path / "external"
    root.mkdir()
    disk.mkdir()
    (root / "data").symlink_to(disk, target_is_directory=True)
    source = tmp_path / "lecture.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((30, 30), "Lecture notes")
        if with_image:
            pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8), False)
            pixmap.clear_with(120)
            page.insert_image(fitz.Rect(30, 50, 80, 100), pixmap=pixmap)
        pdf.save(source)

    kb = KnowledgeBaseApp(root)
    try:
        item_id = kb.add(str(source))[0]["item_id"]
        result = kb.extract(item_id)[0]
        assert result["status"] == "extracted", result
        raw = kb.db.get_assets(item_id, "raw_document")[0]
        manifest_asset = kb.db.get_assets(item_id, "pdf_images_manifest")[0]
        manifest_file = root / manifest_asset["rel_path"]
        manifest = json.loads(manifest_file.read_text())
        assert manifest["source_path"] == raw["rel_path"]
        assert Path(manifest["source_path"]).parts[:3] == ("data", "items", item_id)
        assert (root / manifest["source_path"]).read_bytes() == source.read_bytes()
        assert len(manifest["images"]) == int(with_image)
        for image in manifest["images"]:
            assert image["path"].startswith(f"data/items/{item_id}/extracted/pdf_images/images/")
            assert (root / image["path"]).is_file()
        assert kb.extract(item_id)[0]["pdf_images"]["cached"]
        assert kb.extract(item_id, force=True)[0]["status"] == "extracted"
        for image in json.loads(manifest_file.read_text())["images"]:
            assert (root / image["path"]).is_file()
    finally:
        kb.db.close()
