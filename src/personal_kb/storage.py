from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config import AppPaths


@dataclass(frozen=True)
class ItemPaths:
    item_dir: Path
    raw_dir: Path
    extracted_dir: Path
    normalized_dir: Path

    def ensure(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.extracted_dir.mkdir(parents=True, exist_ok=True)
        self.normalized_dir.mkdir(parents=True, exist_ok=True)


def stable_id(prefix: str, raw_key: str, length: int = 16) -> str:
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:length]
    return f"{prefix}_{digest}"


def item_paths(paths: AppPaths, item_id: str) -> ItemPaths:
    item_dir = paths.items_dir / item_id
    return ItemPaths(
        item_dir=item_dir,
        raw_dir=item_dir / "raw",
        extracted_dir=item_dir / "extracted",
        normalized_dir=item_dir / "normalized",
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def rel_path(root: Path, path: Path) -> str:
    """Return a stable project-relative asset path.

    Managed storage can be relocated by making a top-level project directory,
    such as ``data/``, a symlink to another filesystem.  Resolving both paths
    first would lose that logical path and incorrectly reject valid assets.
    Preserve the symlink name in the stored path while still rejecting files
    outside the project and its managed symlink targets.
    """
    root = root.resolve()
    resolved_path = path.resolve()
    try:
        return resolved_path.relative_to(root).as_posix()
    except ValueError:
        pass

    for child in root.iterdir():
        if not child.is_symlink() or not child.is_dir():
            continue
        try:
            relative_to_target = resolved_path.relative_to(child.resolve())
        except ValueError:
            continue
        return (Path(child.name) / relative_to_target).as_posix()

    raise ValueError(f"asset path is not inside project root or a managed symlink: {path}")
