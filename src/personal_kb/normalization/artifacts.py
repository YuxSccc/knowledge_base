from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import AppPaths
from ..storage import item_paths, write_json
from ..utils import utc_now_iso
from .types import STAGE1_TEXT


def stage1_dir(paths: AppPaths, item_id: str) -> Path:
    return item_paths(paths, item_id).normalized_dir / "stage1_text"


def stage1_manifest_path(paths: AppPaths, item_id: str) -> Path:
    return stage1_dir(paths, item_id) / "manifest.json"


def stage1_chunk_path(paths: AppPaths, item_id: str, index: int) -> Path:
    return stage1_dir(paths, item_id) / f"chunk_{index:04d}.md"


def write_stage1_manifest(
    paths: AppPaths,
    *,
    item_id: str,
    input_path: Path,
    input_hash: str,
    chunk_count: int,
    ready: bool = False,
) -> None:
    write_json(
        stage1_manifest_path(paths, item_id),
        {
            "schema_version": 3,
            "stage": STAGE1_TEXT,
            "item_id": item_id,
            "input_path": str(input_path),
            "input_hash": input_hash,
            "chunk_count": chunk_count,
            "status": "ready" if ready else "pending",
            "updated_at": utc_now_iso(),
        },
    )


def stage1_state(paths: AppPaths, item_id: str) -> dict[str, Any]:
    manifest_path = stage1_manifest_path(paths, item_id)
    if not manifest_path.exists():
        return {"ready": False, "status": "missing"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"ready": False, "status": "invalid_manifest"}
    chunk_count = int(manifest.get("chunk_count") or 0)
    if chunk_count < 1:
        return {"ready": False, "status": "invalid_chunk_count"}
    missing = [index for index in range(1, chunk_count + 1) if not stage1_chunk_path(paths, item_id, index).exists()]
    return {
        "ready": not missing,
        "status": "ready" if not missing else "missing_chunks",
        "chunk_count": chunk_count,
        "missing_chunks": missing,
        "manifest": manifest,
    }


def write_ready_stage1_manifests(paths: AppPaths, batch_manifest: dict[str, Any]) -> None:
    by_item: dict[str, list[dict[str, Any]]] = {}
    for row in batch_manifest.get("items", []):
        by_item.setdefault(str(row["item_id"]), []).append(row)
    for item_id, rows in by_item.items():
        manifest_path = stage1_manifest_path(paths, item_id)
        if not manifest_path.exists():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        chunk_count = int(manifest.get("chunk_count") or len(rows))
        if all(stage1_chunk_path(paths, item_id, index).exists() for index in range(1, chunk_count + 1)):
            manifest["status"] = "ready"
            manifest["updated_at"] = utc_now_iso()
            write_json(manifest_path, manifest)


def read_stage1_notes(paths: AppPaths, item_id: str) -> list[dict[str, Any]]:
    state = stage1_state(paths, item_id)
    if not state["ready"]:
        raise RuntimeError(f"stage1 text notes are not ready for {item_id}: {state.get('status')}")
    notes: list[dict[str, Any]] = []
    for index in range(1, int(state["chunk_count"]) + 1):
        path = stage1_chunk_path(paths, item_id, index)
        notes.append({"chunk_index": index, "path": path, "content": path.read_text(encoding="utf-8")})
    return notes
