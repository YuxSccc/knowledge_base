from __future__ import annotations

import logging
import random
import shutil
from pathlib import Path
from typing import Any

from .config import AppPaths
from .db import Database
from .ingest_common import register_file_asset
from .storage import item_paths, rel_path, sha256_file, write_json
from .utils import utc_now_iso

logger = logging.getLogger(__name__)

PDF_IMAGE_MAX_PER_PAGE_AVG = 3
PDF_IMAGE_MAX_TOTAL = 100


class PdfImageExtractionService:
    """Extract bounded PDF image artifacts into the item's extracted directory.

    This stage is local-only. It does not call OCR or visual LLM APIs. The goal
    is to preserve candidate chart/table images for later visual processing
    without letting image-heavy PDFs explode the artifact count.
    """

    def __init__(self, *, root: Path, paths: AppPaths, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.db = db

    def ensure_pdf_images(
        self, item: dict[str, Any], raw_pdf_path: Path, *, force: bool = False, extracted_dir: Path | None = None
    ) -> dict[str, Any]:
        item_id = str(item["item_id"])
        raw_pdf_path = raw_pdf_path.expanduser().resolve()
        if raw_pdf_path.suffix.lower() != ".pdf":
            return {"status": "skipped_not_pdf", "item_id": item_id}
        if not raw_pdf_path.exists():
            return {"status": "missing_pdf", "item_id": item_id}

        source_hash = sha256_file(raw_pdf_path)
        published_dir = item_paths(self.paths, item_id).extracted_dir
        output_dir = (extracted_dir or published_dir) / "pdf_images"
        manifest_path = output_dir / "manifest.json"
        published_manifest_path = published_dir / "pdf_images" / manifest_path.name
        if not force and self._is_cache_current(manifest_path, source_hash):
            manifest = self._read_manifest(manifest_path)
            return {
                "status": "ready",
                "cached": True,
                "manifest_path": str(published_manifest_path),
                "selected_count": len(manifest.get("images") or []),
                "discovered_count": manifest.get("discovered_count", 0),
                "cap": manifest.get("cap", 0),
            }

        if (force or extracted_dir is not None) and output_dir.exists():
            shutil.rmtree(output_dir)
        images_dir = output_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)

        manifest = self._extract_images(item_id=item_id, raw_pdf_path=raw_pdf_path, source_hash=source_hash, images_dir=images_dir)
        if extracted_dir is not None:
            for image in manifest["images"]:
                image["path"] = rel_path(self.root, published_manifest_path.parent / "images" / Path(image["path"]).name)
        write_json(manifest_path, manifest)
        register_file_asset(
            self.db,
            root=self.root,
            item_id=item_id,
            asset_type="pdf_images_manifest",
            path=manifest_path,
            metadata_json={"kind": "pdf_images_manifest"},
            published_path=published_manifest_path,
        )
        return {
            "status": "ready",
            "cached": False,
            "manifest_path": str(published_manifest_path),
            "selected_count": len(manifest.get("images") or []),
            "discovered_count": manifest.get("discovered_count", 0),
            "cap": manifest.get("cap", 0),
        }

    def _extract_images(self, *, item_id: str, raw_pdf_path: Path, source_hash: str, images_dir: Path) -> dict[str, Any]:
        try:
            import fitz  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - dependency is tested by integration env
            raise RuntimeError("PyMuPDF is required for PDF image extraction; install pymupdf") from exc

        discovered: list[dict[str, Any]] = []
        with fitz.open(str(raw_pdf_path)) as doc:
            page_count = len(doc)
            for page_index in range(page_count):
                page = doc[page_index]
                for image_index, image in enumerate(page.get_images(full=True), start=1):
                    xref = int(image[0])
                    width = int(image[2] or 0)
                    height = int(image[3] or 0)
                    discovered.append(
                        {
                            "page_number": page_index + 1,
                            "image_index": image_index,
                            "xref": xref,
                            "width": width,
                            "height": height,
                            "area": width * height,
                        }
                    )

            cap = min(PDF_IMAGE_MAX_TOTAL, max(0, page_count * PDF_IMAGE_MAX_PER_PAGE_AVG))
            selected = self._sample_images(discovered, cap=cap, seed=source_hash)
            output_images: list[dict[str, Any]] = []
            failed: list[dict[str, Any]] = []
            for selected_index, meta in enumerate(selected, start=1):
                try:
                    extracted = doc.extract_image(int(meta["xref"]))
                    data = extracted.get("image")
                    extension = str(extracted.get("ext") or "png").lower().lstrip(".")
                    if not data:
                        continue
                    filename = f"page_{int(meta['page_number']):04d}_image_{int(meta['image_index']):03d}_{selected_index:04d}.{extension}"
                    path = images_dir / filename
                    path.write_bytes(data)
                    output_images.append(
                        {
                            **meta,
                            "selected_index": selected_index,
                            "path": rel_path(self.root, path),
                            "size_bytes": path.stat().st_size,
                            "extension": extension,
                            "sha256": sha256_file(path),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    failed.append({**meta, "error": str(exc)})

        return {
            "item_id": item_id,
            "source_path": rel_path(self.root, raw_pdf_path),
            "source_sha256": source_hash,
            "generated_at": utc_now_iso(),
            "page_count": page_count,
            "discovered_count": len(discovered),
            "cap": cap,
            "sampling": {
                "max_per_page_average": PDF_IMAGE_MAX_PER_PAGE_AVG,
                "max_total": PDF_IMAGE_MAX_TOTAL,
                "method": "deterministic_random_sample_when_over_cap",
                "seed_sha256": source_hash,
            },
            "images": output_images,
            "failed": failed,
        }

    def _sample_images(self, images: list[dict[str, Any]], *, cap: int, seed: str) -> list[dict[str, Any]]:
        if cap <= 0:
            return []
        if len(images) <= cap:
            return list(images)
        rng = random.Random(seed)
        sampled = rng.sample(images, cap)
        return sorted(sampled, key=lambda item: (int(item["page_number"]), int(item["image_index"])))

    def _is_cache_current(self, manifest_path: Path, source_hash: str) -> bool:
        manifest = self._read_manifest(manifest_path)
        if not manifest:
            return False
        if manifest.get("source_sha256") != source_hash:
            return False
        for image in manifest.get("images") or []:
            rel = image.get("path")
            if not rel or not (self.root / str(rel)).exists():
                return False
        return True

    def _read_manifest(self, manifest_path: Path) -> dict[str, Any]:
        if not manifest_path.exists():
            return {}
        try:
            import json

            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
