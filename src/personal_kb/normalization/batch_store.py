from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from filelock import BaseFileLock, FileLock, Timeout

from ..config import AppPaths
from ..storage import stable_id, write_json
from .types import BATCH_TOOL_DIR, STAGE2_MERGE


class InvalidBatchManifest(ValueError):
    """A pending normalize manifest could not be read or validated."""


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

    def read_manifest(self, manifest_path: Path) -> dict[str, Any] | None:
        with self._file_lock("manifests"):
            return self._read_manifest(manifest_path)

    @staticmethod
    def _read_manifest(manifest_path: Path) -> dict[str, Any] | None:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise InvalidBatchManifest(str(exc)) from exc
        if not isinstance(manifest, dict) or not isinstance(manifest.get("batch_id"), str) or not manifest["batch_id"]:
            raise InvalidBatchManifest("missing or invalid batch_id")
        items = manifest.get("items")
        if not isinstance(items, list):
            raise InvalidBatchManifest("missing or invalid items list")
        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict) or not all(
                isinstance(item.get(key), str) and item[key]
                for key in ("item_id", "custom_id", "input_hash", "output_path")
            ):
                raise InvalidBatchManifest(f"invalid request at position {index}")
            if item.get("prompt_meta") is not None and not isinstance(item["prompt_meta"], dict):
                raise InvalidBatchManifest(f"invalid prompt metadata at position {index}")
        return manifest

    def _valid_pending_manifests(self) -> Iterator[tuple[Path, dict[str, Any]]]:
        # The collector reports unreadable manifests. Indexing pending stages
        # and detaching an unrelated item can proceed using the readable ones.
        for path in self.pending_manifest_paths():
            try:
                manifest = self._read_manifest(path)
            except InvalidBatchManifest:
                continue
            if manifest is not None:
                yield path, manifest

    def _file_lock(self, name: str) -> BaseFileLock:
        lock_dir = self.paths.tool_cache_dir / BATCH_TOOL_DIR / ".locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        return FileLock(str(lock_dir / f"{name}.lock"))

    @contextmanager
    def item_lock(self, item_id: str, *, blocking: bool = False) -> Iterator[bool]:
        lock = self._file_lock(stable_id("item", item_id, length=32))
        try:
            lock.acquire(timeout=-1 if blocking else 0)
        except Timeout:
            yield False
            return
        try:
            yield True
        finally:
            lock.release()

    def write_manifest(self, manifest_path: Path, manifest: dict[str, Any]) -> None:
        with self._file_lock("manifests"):
            write_json(manifest_path, manifest)

    def move_to_completed(self, manifest_path: Path) -> Path:
        with self._file_lock("manifests"):
            completed_path = self.completed_manifest_path(manifest_path.name)
            manifest_path.replace(completed_path)
            return completed_path

    def pending_item_stages(self) -> dict[str, dict[str, dict[str, Any]]]:
        mapping: dict[str, dict[str, dict[str, Any]]] = {}
        with self._file_lock("manifests"):
            for manifest_path, manifest in self._valid_pending_manifests():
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
        with self._file_lock("manifests"):
            for manifest_path, manifest in self._valid_pending_manifests():
                original_items = list(manifest.get("items", []))
                kept_items = [item for item in original_items if str(item["item_id"]) not in drop_ids]
                if len(kept_items) == len(original_items):
                    continue
                if not kept_items:
                    manifest_path.unlink(missing_ok=True)
                    continue
                manifest["items"] = kept_items
                write_json(manifest_path, manifest)
