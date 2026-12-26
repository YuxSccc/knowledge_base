from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from filelock import FileLock

from .config import AppPaths
from .db import Database
from .normalize import NormalizationService
from .retrieval.indexing import IndexService
from .storage import item_paths, stable_id


def extraction_lock(paths: AppPaths, item_id: str) -> FileLock:
    """Serialize extraction and full deletion before either takes the index lock."""
    locks = paths.tool_cache_dir / "extract_locks"
    locks.mkdir(parents=True, exist_ok=True)
    return FileLock(locks / f"{stable_id('item', item_id, length=32)}.lock")


@dataclass(frozen=True)
class ItemCleanup:
    """Coordinate local removal and retryable index cleanup for resolved items."""

    paths: AppPaths
    db: Database
    normalizer: NormalizationService
    indexer: IndexService

    def delete_notes(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        notes = self.remove_local_notes([str(item["item_id"]) for item in items])
        return {"notes": notes, "index_cleanup": self.retry_pending_index_cleanup(items)}

    def queue_before_publish(self, item_id: str) -> None:
        """Hide old search results before extracted files are replaced."""
        with self.indexer.index_lock():
            self._queue_existing_index([item_id])

    def remove_local_notes(self, item_ids: list[str], *, after_extraction: bool = False) -> dict[str, Any]:
        with self.indexer.index_lock():
            if after_extraction:
                # Publication can resume after a restart. Recheck under the lock.
                self._queue_existing_index(item_ids)
            else:
                # Explicit deletion also covers old index entries without metadata.
                self.indexer.queue_local_index_cleanup(item_ids)
            return self.normalizer.delete_notes(item_ids)

    def _queue_existing_index(self, item_ids: list[str]) -> None:
        stale = [
            item_id
            for item_id in item_ids
            if self.db.get_normalized_note(item_id) or self.db.get_item_index_status(item_id)
        ]
        if stale:
            self.indexer.queue_local_index_cleanup(stale)

    def retry_pending_index_cleanup(self, items: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not items:
            return None
        pending = set(self.indexer.pending_index_cleanup())
        queued = [item for item in items if str(item["item_id"]) in pending]
        return self.indexer.delete_items_best_effort(queued) if queued else None

    def delete_items(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {"status": "deleted", "item_ids": [], "count": 0}
        deleted: list[dict[str, Any]] = []
        removed_dirs: list[str] = []
        errors: list[dict[str, str]] = []
        note_count = 0
        store = self.normalizer.batch_store
        for item in items:
            item_id = str(item["item_id"])
            item_dir = item_paths(self.paths, item_id).item_dir
            with (
                extraction_lock(self.paths, item_id),
                self.indexer.index_lock(),
                store.item_lock(item_id, blocking=True),
            ):
                # Retain the row for retry even if only part of the tree could be removed.
                try:
                    if _remove_item_directory(item_dir):
                        removed_dirs.append(str(item_dir))
                    store.remove_items([item_id])
                except OSError as exc:
                    errors.append({"item_id": item_id, "error": str(exc)})
                    continue
                self.indexer.queue_local_index_cleanup([item_id])
                has_note = self.db.get_normalized_note(item_id) is not None
                # Foreign keys cascade to notes, stage runs and assets.
                if self.db.delete_items([item_id]):
                    deleted.append(item)
                    note_count += int(has_note)
        item_ids = [str(item["item_id"]) for item in deleted]
        index_cleanup = self.retry_pending_index_cleanup(deleted)
        return {
            "status": "deleted" if not errors else "partial" if deleted else "failed",
            "item_ids": item_ids,
            "count": len(item_ids),
            "errors": errors,
            "note_cleanup": {"status": "deleted", "item_ids": item_ids, "count": note_count},
            "removed_dirs": removed_dirs,
            "index_cleanup": index_cleanup,
            "sync_cleanup": None,
        }


def _remove_item_directory(path: Path) -> bool:
    # Only a missing root is safe to treat as a completed earlier attempt.
    # Path.exists() can also return False for inaccessible directories.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    shutil.rmtree(path)
    return True
