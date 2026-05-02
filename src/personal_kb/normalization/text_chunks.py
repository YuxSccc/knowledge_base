from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ..storage import item_paths


NORMALIZE_INPUT_FILENAMES = (
    "source_text.md",
    "transcript.md",
    "source_text.txt",
    "transcript.txt",
    "transcript_sparse.md",
)


def sanitize_source_text_for_prompt(text: str) -> str:
    return text.replace('"', "'")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def split_text(text: str, *, normalize_chunk_chars: int) -> list[str]:
    max_chars = max(4000, int(normalize_chunk_chars))
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("normalize input is empty")
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    paragraphs = cleaned.splitlines()
    current: list[str] = []
    current_len = 0
    for paragraph in paragraphs:
        piece = paragraph.rstrip()
        piece_len = len(piece) + 1
        if current and current_len + piece_len > max_chars:
            chunks.append("\n".join(current).strip())
            current = []
            current_len = 0
        if piece_len > max_chars:
            if current:
                chunks.append("\n".join(current).strip())
                current = []
                current_len = 0
            for start in range(0, len(piece), max_chars):
                chunks.append(piece[start : start + max_chars].strip())
            continue
        current.append(piece)
        current_len += piece_len
    if current:
        chunks.append("\n".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def normalize_input_path(paths: Any, item_id: str) -> Path:
    item_storage_paths = item_paths(paths, item_id)
    candidates = [item_storage_paths.extracted_dir / filename for filename in NORMALIZE_INPUT_FILENAMES]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"missing normalize input files under {item_storage_paths.extracted_dir}")
