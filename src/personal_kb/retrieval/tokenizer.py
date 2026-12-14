"""Use the same segmentation for FTS5 documents and search terms."""

from __future__ import annotations

import re
from typing import Any

_GROUPS = (
    ("topic", "canonical_terms", "title", "canonical_title"),
    ("summary",),
    ("surface_terms", "instruments", "entities", "details", "tables_text", "doc_summary"),
)
_WORD = re.compile(r"\w+")


def tokenize(text: str) -> str:
    # Library browsing and imports unrelated to search don't need the dictionary.
    import jieba

    return " ".join(word.lower() for word in jieba.cut_for_search(text, HMM=False) if _WORD.fullmatch(word))


def card_terms(payload: dict[str, Any]) -> tuple[str, ...]:
    columns = []
    for fields in _GROUPS:
        values = []
        for field in fields:
            value = payload.get(field) or ""
            values.extend([value] if isinstance(value, str) else value)
        columns.append(tokenize(" ".join(dict.fromkeys(part for part in values if part))))
    return tuple(columns)
