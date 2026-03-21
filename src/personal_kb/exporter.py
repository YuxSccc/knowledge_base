from __future__ import annotations

import logging
import shutil
from pathlib import Path

from .utils import sanitize_filename

logger = logging.getLogger(__name__)

FORMAT_TO_SOURCE = {
    "plain": ("txt", "transcript.txt"),
    "markdown": ("md", "transcript_sparse.md"),
    "markdown-full": ("full.md", "transcript.md"),
    "json": ("json", "transcript.json"),
}


class Exporter:
    def export_items(
        self,
        items: list[dict[str, object]],
        *,
        root: Path,
        output_dir: Path,
        export_format: str,
    ) -> list[str]:
        output_dir.mkdir(parents=True, exist_ok=True)
        formats = list(FORMAT_TO_SOURCE.keys()) if export_format == "all" else [export_format]
        exported: list[str] = []
        for item in items:
            creator_name = str(item.get("creator_name") or "Unknown")
            title = str(item["title"])
            item_id = str(item["item_id"])
            extracted_dir = root / "data" / "items" / item_id / "extracted"
            base_name = sanitize_filename(f"{creator_name}_{title}")
            for current_format in formats:
                suffix, source_name = FORMAT_TO_SOURCE[current_format]
                source_path = extracted_dir / source_name
                if not source_path.exists():
                    raise FileNotFoundError(f"missing source file for export: {source_path}")
                target_path = self._dedupe_target(output_dir / f"{base_name}.{suffix}")
                shutil.copy2(source_path, target_path)
                logger.info("exported item_id=%s format=%s target=%s", item_id, current_format, target_path)
                exported.append(str(target_path))
        return exported

    def _dedupe_target(self, target_path: Path) -> Path:
        if not target_path.exists():
            return target_path
        stem = target_path.stem
        suffix = target_path.suffix
        parent = target_path.parent
        counter = 2
        while True:
            candidate = parent / f"{stem}_{counter}{suffix}"
            if not candidate.exists():
                return candidate
            counter += 1
