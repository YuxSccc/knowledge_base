from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..db import Database
from ..note_adapter import is_supported_structured_note
from .utils import _dict_list, _document_ranking_text, _join_search_text, _string_list, _tables_text, _to_ts


@dataclass(frozen=True)
class ElasticsearchTopicCardDocument:
    id: str
    item_id: str
    payload: dict[str, Any]
    embedding_text: str


class ElasticsearchDocumentBuilder:
    def __init__(self, *, db: Database) -> None:
        self.db = db

    def build(self, item: dict[str, Any]) -> list[ElasticsearchTopicCardDocument]:
        note = self.db.get_normalized_note(str(item["item_id"]))
        if not note or note.get("status") != "succeeded":
            return []
        note_json = note.get("note_json")
        if not is_supported_structured_note(note_json):
            return []

        item_id = str(item["item_id"])
        series_rows = _dict_list(note_json.get("series"))
        series_ids = _string_list([row.get("id") for row in series_rows])
        series_names = _string_list([row.get("name") for row in series_rows])
        organizations = _string_list(note_json.get("organizations"))
        published_at = str(item.get("source_published_at") or note_json.get("published_at") or "")
        common = {
            "item_id": item_id,
            "title": str(item.get("title") or note_json.get("title") or ""),
            "canonical_title": str(note_json.get("canonical_title") or item.get("title") or ""),
            "creator": str(item.get("creator_name") or note_json.get("creator") or ""),
            "organizations": organizations,
            "source_type": str(item.get("source_type") or note_json.get("source_type") or ""),
            "source_url": str(item.get("source_url") or note_json.get("source_url") or ""),
            "published_at": published_at,
            "published_at_ts": _to_ts(published_at) or 0,
            "series_ids": series_ids,
            "series_names": series_names,
            "source_shape": str(note_json.get("source_shape") or ""),
            "coverage_density": str(note_json.get("coverage_density") or ""),
            "time_sensitivity": str(note_json.get("time_sensitivity") or ""),
            "doc_description": str(note_json.get("doc_description") or ""),
            "doc_summary": str(note_json.get("doc_summary") or ""),
            "primary_topics": _string_list(note_json.get("primary_topics")),
            "secondary_topics": _string_list(note_json.get("secondary_topics")),
            "doc_canonical_terms": _string_list(note_json.get("canonical_terms")),
            "doc_surface_terms": _string_list(note_json.get("surface_terms")),
        }
        documents: list[ElasticsearchTopicCardDocument] = []
        for index, card in enumerate(_dict_list(note_json.get("topic_cards")), start=1):
            details = _string_list(card.get("details"))
            tables = _dict_list(card.get("tables"))
            tables_text = _tables_text(tables)
            canonical_terms = _string_list(card.get("canonical_terms"))
            surface_terms = _string_list(card.get("surface_terms"))
            instruments = _string_list(card.get("instruments"))
            entities = _string_list(card.get("entities"))
            payload = {
                **common,
                "card_index": index,
                "topic": str(card.get("topic") or ""),
                "types": _string_list(card.get("types")),
                "summary": str(card.get("summary") or ""),
                "details": details,
                "tables": tables,
                "tables_text": tables_text,
                "canonical_terms": canonical_terms,
                "surface_terms": surface_terms,
                "instruments": instruments,
                "entities": entities,
                "time_horizon": str(card.get("time_horizon") or ""),
                "evidence_refs": _string_list(card.get("evidence_refs")),
            }
            payload["search_text"] = _join_search_text(
                [
                    payload["topic"],
                    payload["summary"],
                    canonical_terms,
                    surface_terms,
                    instruments,
                    entities,
                ]
            )
            documents.append(
                ElasticsearchTopicCardDocument(
                    id=f"{item_id}::card::{index}",
                    item_id=item_id,
                    payload=payload,
                    embedding_text=_document_ranking_text(payload),
                )
            )
        return documents
