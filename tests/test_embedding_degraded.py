from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from test_elasticsearch import _query_bool, _seed, _settings

from personal_kb.config import AppPaths
from personal_kb.db import Database
from personal_kb.retrieval.search import ElasticsearchRetrievalService


class EmbeddingDegradedSearchTests(unittest.TestCase):
    def test_old_index_keeps_date_only_discovery_and_raw_lexical_queries_usable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            paths = AppPaths.from_root(root)
            paths.ensure()
            db = Database(paths.meta_db)
            self.addCleanup(db.close)
            item = _seed(db, paths)
            service = ElasticsearchRetrievalService(root=root, paths=paths, settings=_settings(root), db=db)
            for mode, query, should_use_vectors, should_match_all in (
                ("discover_recent", "昨天发了什么", False, True),
                ("topic_summary", "石油", False, False),
                ("discover_recent", "昨天发了什么", True, False),
            ):
                with (
                    self.subTest(mode=mode, should_use_vectors=should_use_vectors),
                    patch("personal_kb.retrieval.search.ElasticsearchClient") as client_cls,
                    patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser_cls,
                    patch.object(service.embedding_client, "embed_query", return_value=[0.1] * 1024) as embed,
                    patch.object(service.rerank_client, "rerank", side_effect=RuntimeError("unavailable")),
                ):
                    client = client_cls.return_value
                    client.has_current_embedding_space.return_value = should_use_vectors
                    parser_cls.return_value.parse.return_value = SimpleNamespace(
                        validated_schema={
                            "mode": mode,
                            "time_range": {"preset": "yesterday"},
                            "sort": [{"field": "published_at", "order": "desc"}],
                        },
                        catalog={},
                        to_dict=dict,
                    )
                    client.search.return_value = {
                        "hits": {"hits": [{"_id": "card", "_source": {"item_id": item["item_id"]}}]},
                    }
                    result = service.retrieve(query)
                    bm25_request = result["retrieval_plan"]["bm25_request"]
                    bm25_query = _query_bool(bm25_request)
                    self.assertIn(
                        {"range": {"published_at": {"gte": "now-1d/d", "lt": "now/d", "time_zone": "Asia/Shanghai"}}},
                        bm25_query["filter"],
                    )
                    self.assertEqual(bm25_request["sort"][0], {"published_at_ts": {"order": "desc", "missing": "_last"}})
                    if should_match_all:
                        self.assertEqual(bm25_query["must"], [{"match_all": {}}])
                    else:
                        self.assertEqual(bm25_query["must"][0]["multi_match"]["query"], query)
                    self.assertEqual(embed.called, should_use_vectors)
                    self.assertEqual([row["item_id"] for row in result["grouped_hits"]], [item["item_id"]])
