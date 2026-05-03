from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import AppPaths
from ..storage import write_json
from .types import BATCH_TOOL_DIR, STAGE2_MERGE


class NormalizeBatchStore:
    """Filesystem store for pending/completed normalize batch manifests."""

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths

    def pending_dir(self) -> Path:
        root = self.paths.tool_cache_dir / BATCH_TOOL_DIR / "pending"
        root.mkdir(parents=True, exist_ok=True)
        self.completed_dir().mkdir(parents=True, exist_ok=True)
        return root

    def completed_dir(self) -> Path:
        return self.paths.tool_cache_dir / BATCH_TOOL_DIR / "completed"

    def completed_manifest_path(self, name: str) -> Path:
        completed = self.completed_dir()
        completed.mkdir(parents=True, exist_ok=True)
        return completed / name

    def pending_manifest_paths(self) -> list[Path]:
        return sorted(self.pending_dir().glob("*.json"))

    def read_manifest(self, manifest_path: Path) -> dict[str, Any]:
        return json.loads(manifest_path.read_text(encoding="utf-8"))

    def write_manifest(self, manifest_path: Path, manifest: dict[str, Any]) -> None:
        write_json(manifest_path, manifest)

    def move_to_completed(self, manifest_path: Path) -> Path:
        completed_path = self.completed_manifest_path(manifest_path.name)
        manifest_path.rename(completed_path)
        return completed_path

    def pending_item_stages(self) -> dict[str, dict[str, dict[str, Any]]]:
        mapping: dict[str, dict[str, dict[str, Any]]] = {}
        for manifest_path in self.pending_manifest_paths():
            manifest = self.read_manifest(manifest_path)
            batch_id = str(manifest["batch_id"])
            stage = str(manifest.get("stage") or STAGE2_MERGE)
            for item in manifest.get("items", []):
                item_id = str(item["item_id"])
                mapping.setdefault(item_id, {})[stage] = {
                    "stage": stage,
                    "batch_id": batch_id,
                    "manifest_path": str(manifest_path),
                    "items": manifest.get("items", []),
                }
        return mapping

    def remove_items(self, item_ids: list[str]) -> None:
        drop_ids = {str(item_id) for item_id in item_ids}
        for manifest_path in self.pending_manifest_paths():
            manifest = self.read_manifest(manifest_path)
            original_items = list(manifest.get("items", []))
            kept_items = [item for item in original_items if str(item["item_id"]) not in drop_ids]
            if len(kept_items) == len(original_items):
                continue
            if not kept_items:
                manifest_path.unlink(missing_ok=True)
                continue
            manifest["items"] = kept_items
            self.write_manifest(manifest_path, manifest)
