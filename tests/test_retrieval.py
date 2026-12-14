from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.query_schema import CanonicalQuery
from personal_kb.retrieval.clients import DashScopeEmbeddingClient
from personal_kb.retrieval.documents import DocumentBuilder
from personal_kb.retrieval.ranking import group_by_item
from personal_kb.storage import item_paths, write_json


def _settings(root: Path) -> Settings:
    return Settings.from_mapping(root, {})


def _now() -> str:
    return "2026-04-01T00:00:00+08:00"


def _seed(db: Database, paths: AppPaths, *, item_id: str = "item_a", v2: bool = True) -> dict:
    db.upsert_creator(
        {
            "creator_id": "creator_a",
            "source_type": "test_creator",
            "canonical_key": "creator:a",
            "display_name": "Ariston",
            "source_url": "",
            "source_native": {},
            "created_at": _now(),
            "updated_at": _now(),
        }
    )
    db.upsert_item(
        {
            "item_id": item_id,
            "source_type": "zsxq_pdf_document",
            "canonical_key": f"item:{item_id}",
            "source_url": "https://example.com",
            "title": "Weekly",
            "creator_id": "creator_a",
            "source_published_at": _now(),
            "source_published_at_raw": _now(),
            "source_timezone": "Asia/Shanghai",
            "ingested_at": _now(),
            "group_key": None,
            "group_title": "group",
            "sequence_no": None,
            "variant_label": None,
            "source_native": {},
            "status": "ready",
            "updated_at": _now(),
        }
    )
    note_json = (
        {
            "schema_version": 3,
            "creator": "Ariston",
            "title": "Weekly",
            "canonical_title": "Weekly",
            "source_type": "zsxq_pdf_document",
            "source_url": "https://example.com",
            "published_at": _now(),
            "generated_at": _now(),
            "series": [{"id": "weekly_wrap", "name": "WEEKLY WRAP", "organization_name": "地平线"}],
            "organizations": ["地平线"],
            "source_shape": "roundup",
            "coverage_density": "broad",
            "time_sensitivity": "high",
            "doc_description": "周报描述",
            "doc_summary": "周报总结",
            "primary_topics": ["石油"],
            "secondary_topics": [],
            "canonical_terms": ["原油"],
            "surface_terms": ["石油"],
            "topic_cards": [
                {
                    "topic": "石油",
                    "types": ["viewpoint"],
                    "summary": "石油观点",
                    "details": ["供需改善但地缘风险仍高。"],
                    "tables": [
                        {
                            "title": "原油库存变化",
                            "columns": ["项目", "变化"],
                            "rows": [["库存", "下降"], ["供应", "偏紧"], ["需求", "稳定"]],
                            "notes": "",
                        }
                    ],
                    "canonical_terms": ["原油"],
                    "surface_terms": ["石油"],
                    "instruments": ["原油"],
                    "entities": [],
                    "time_horizon": "",
                    "evidence_refs": [],
                },
                {
                    "topic": "黄金",
                    "types": ["risk", "prediction"],
                    "summary": "黄金观点",
                    "details": ["实际利率下行会提高黄金吸引力。"],
                    "canonical_terms": ["黄金"],
                    "surface_terms": ["金"],
                    "instruments": ["黄金"],
                    "entities": [],
                    "time_horizon": "",
                    "evidence_refs": [],
                },
            ],
            "quality_flags": [],
        }
        if v2
        else {"summary_bullets": ["old"]}
    )
    db.upsert_normalized_note(
        {
            "note_id": f"note:{item_id}",
            "item_id": item_id,
            "provider": "test",
            "model_name": "test",
            "status": "succeeded",
            "note_json": note_json,
            "generated_at": _now(),
            "updated_at": _now(),
            "error_text": None,
        }
    )
    item_paths(paths, item_id).ensure()
    write_json(item_paths(paths, item_id).normalized_dir / "structured_note.json", note_json)
    return db.get_item(item_id)


class RetrievalTests(unittest.TestCase):
    def test_embedding_client_keeps_usage_from_provider_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _settings(root).__class__(
                **{
                    **_settings(root).__dict__,
                    "embedding_api_key": "embedding-key",
                    "embedding_batch_size": 2,
                }
            )
            response = MagicMock()
            response.raise_for_status.return_value = None
            response.json.return_value = {
                "data": [{"index": 0, "embedding": [0.1] * 1024}],
                "usage": {"input_tokens": 7, "total_tokens": 7},
            }
            with patch("personal_kb.retrieval.clients.httpx.post", return_value=response):
                vectors = DashScopeEmbeddingClient(settings=settings).embed_texts(["大豆观点"])

        self.assertEqual(len(vectors), 1)
        client = DashScopeEmbeddingClient(settings=settings)
        with patch("personal_kb.retrieval.clients.httpx.post", return_value=response):
            client.embed_texts(["大豆观点"])
        self.assertEqual(client.last_usage["prompt_tokens"], 7)
        self.assertEqual(client.last_usage["completion_tokens"], 0)
        self.assertEqual(client.last_usage["total_tokens"], 7)

    def test_document_builder_emits_one_doc_per_topic_card_without_raw_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths)
                (item_paths(paths, "item_a").extracted_dir / "transcript.txt").write_text(
                    "raw transcript should not leak", encoding="utf-8"
                )
                docs = DocumentBuilder(db=db).build(item)
                self.assertEqual(len(docs), 2)
                self.assertEqual(docs[0].id, "item_a::card::1")
                self.assertEqual(docs[0].payload["series_ids"], ["weekly_wrap"])
                self.assertEqual(docs[0].payload["organizations"], ["地平线"])
                self.assertIn("石油观点", docs[0].payload["search_text"])
                self.assertIn("原油库存变化", docs[0].payload["tables_text"])
                self.assertNotIn("供需改善但地缘风险仍高", docs[0].embedding_text)
                self.assertNotIn("raw transcript should not leak", str(docs[0].payload))
            finally:
                db.close()

    def test_document_builder_skips_v1_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                item = _seed(db, paths, item_id="item_old", v2=False)
                self.assertEqual(DocumentBuilder(db=db).build(item), [])
            finally:
                db.close()

    def test_group_by_item_respects_published_at_first_sort_without_specific_topic(self) -> None:
        canonical = CanonicalQuery.from_dict(
            {
                "mode": "item_summary",
                "time_range": {"preset": "latest", "gte": None, "lte": None},
                "intent_terms": ["观点"],
                "sort": [{"field": "published_at", "order": "desc"}],
                "limit_items": 1,
            }
        )
        hits = [
            {
                "item_id": "old",
                "title": "old",
                "score": 0.99,
                "published_at": "2026-04-12T00:00:00+08:00",
                "published_at_ts": 1775923200,
            },
            {
                "item_id": "new",
                "title": "new",
                "score": 0.10,
                "published_at": "2026-04-26T00:00:00+08:00",
                "published_at_ts": 1777132800,
            },
        ]
        grouped = group_by_item(hits, canonical=canonical, limit=2)
        self.assertEqual([row["item_id"] for row in grouped], ["new", "old"])

    def test_group_by_item_card_cap_is_configurable(self) -> None:
        canonical = CanonicalQuery.from_dict(
            {
                "mode": "topic_summary",
                "sort": [{"field": "relevance", "order": "desc"}],
            }
        )
        hits = [
            {
                "item_id": "item_a",
                "card_index": index,
                "score": float(10 - index),
                "published_at_ts": 100,
                "metadata": {},
            }
            for index in range(1, 7)
        ]

        self.assertEqual(len(group_by_item(hits, canonical=canonical, limit=1)[0]["cards"]), 3)
        self.assertEqual(len(group_by_item(hits, canonical=canonical, limit=1, max_cards_per_item=6)[0]["cards"]), 6)
