from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import Settings


class SettingsTests(unittest.TestCase):
    def test_llm_base_url_defaults_to_openai_compatible_dashscope_url(self) -> None:
        with TemporaryDirectory() as tempdir:
            settings = Settings.from_mapping(Path(tempdir), {})

        self.assertEqual(settings.llm_base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(
            settings.embedding_base_url,
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )

    def test_blank_llm_base_url_uses_default_not_relative_v1_url(self) -> None:
        with TemporaryDirectory() as tempdir:
            settings = Settings.from_mapping(Path(tempdir), {"KB_LLM_BASE_URL": "   "})

        self.assertEqual(settings.llm_base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1")

    def test_model_defaults_for_text_codex_and_visual_stages(self) -> None:
        settings = Settings.from_mapping(ROOT, {})

        self.assertEqual(settings.llm_model, "qwen3.8-flash")
        self.assertEqual(settings.answer_model, settings.llm_model)
        self.assertEqual(settings.codex_model, "gpt-6.2-sol")
        self.assertEqual(settings.codex_reasoning_effort, "high")
        self.assertEqual(settings.visual_frame_selection_model, "qwen3.7-flash")
        self.assertEqual(settings.visual_vision_model, "qwen3.7-flash")

    def test_answer_inherits_the_configured_llm_and_visual_overrides_are_independent(self) -> None:
        settings = Settings.from_mapping(ROOT, {
            "KB_LLM_MODEL": "custom-chat",
            "KB_VISUAL_VISION_MODEL": "custom-vision",
        })

        self.assertEqual(settings.answer_model, "custom-chat")
        self.assertEqual(settings.visual_frame_selection_model, "qwen3.7-flash")
        self.assertEqual(settings.visual_vision_model, "custom-vision")

    def test_embedding_and_rerank_default_to_llm_credentials_and_top30_candidates(self) -> None:
        with TemporaryDirectory() as tempdir:
            env = {
                "KB_LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1/",
                "KB_LLM_API_KEY": "llm-key",
            }
            with patch.dict(os.environ, env, clear=True):
                settings = Settings.from_env(Path(tempdir))

        self.assertEqual(settings.embedding_base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(settings.embedding_api_key, "llm-key")
        self.assertEqual(settings.embedding_model, "text-embedding-v4")
        self.assertEqual(settings.embedding_dimension, 1024)
        self.assertEqual(settings.embedding_batch_size, 10)
        self.assertEqual(settings.rerank_api_key, "llm-key")
        self.assertEqual(settings.rerank_model, "qwen3-rerank")
        self.assertEqual(settings.rerank_top_n, 30)
        self.assertIn("personal investment knowledge base", settings.rerank_instruct)
        self.assertFalse(settings.rerank_return_documents)
        self.assertEqual(settings.retrieval_bm25_candidates, 30)
        self.assertEqual(settings.retrieval_vector_candidates, 30)
        self.assertEqual(settings.retrieval_rerank_candidates, 30)
        self.assertEqual(settings.answer_temperature, 0.2)
        self.assertEqual(settings.answer_max_items, 6)
        self.assertEqual(settings.answer_max_cards_per_item, 3)
        self.assertEqual(settings.answer_backend, "openai_compatible")
        self.assertEqual(settings.normalize_backend, "openai_compatible")
        self.assertEqual(settings.codex_bin, "codex")
        self.assertEqual(settings.codex_workers, 8)

    def test_embedding_and_rerank_can_be_overridden_independently(self) -> None:
        with TemporaryDirectory() as tempdir:
            env = {
                "KB_LLM_API_KEY": "llm-key",
                "KB_EMBEDDING_BASE_URL": "https://embedding.example/v1/",
                "KB_EMBEDDING_API_KEY": "embedding-key",
                "KB_EMBEDDING_MODEL": "embedding-test",
                "KB_EMBEDDING_DIMENSION": "768",
                "KB_EMBEDDING_BATCH_SIZE": "8",
                "KB_RERANK_URL": "https://rerank.example/api",
                "KB_RERANK_API_KEY": "rerank-key",
                "KB_RERANK_MODEL": "rerank-test",
                "KB_RERANK_TOP_N": "11",
                "KB_RERANK_INSTRUCT": "Rank by investment usefulness.",
                "KB_RERANK_RETURN_DOCUMENTS": "1",
                "KB_RETRIEVAL_BM25_CANDIDATES": "12",
                "KB_RETRIEVAL_VECTOR_CANDIDATES": "16",
                "KB_RETRIEVAL_RERANK_CANDIDATES": "18",
                "KB_ANSWER_MODEL": "answer-test",
                "KB_ANSWER_TEMPERATURE": "0.1",
                "KB_ANSWER_TIMEOUT_SECONDS": "90",
                "KB_ANSWER_MAX_ITEMS": "4",
                "KB_ANSWER_MAX_CARDS_PER_ITEM": "2",
                "KB_ANSWER_BACKEND": "codex_subagent",
                "KB_NORMALIZE_BACKEND": "codex_subagent",
                "KB_CODEX_BIN": "/usr/local/bin/codex",
                "KB_CODEX_MODEL": "gpt-5.5-test",
                "KB_CODEX_REASONING_EFFORT": "xhigh",
                "KB_CODEX_WORKERS": "3",
            }
            with patch.dict(os.environ, env, clear=True):
                settings = Settings.from_env(Path(tempdir))

        self.assertEqual(settings.embedding_base_url, "https://embedding.example/v1")
        self.assertEqual(settings.embedding_api_key, "embedding-key")
        self.assertEqual(settings.embedding_model, "embedding-test")
        self.assertEqual(settings.embedding_dimension, 768)
        self.assertEqual(settings.embedding_batch_size, 8)
        self.assertEqual(settings.rerank_url, "https://rerank.example/api")
        self.assertEqual(settings.rerank_api_key, "rerank-key")
        self.assertEqual(settings.rerank_model, "rerank-test")
        self.assertEqual(settings.rerank_top_n, 11)
        self.assertEqual(settings.rerank_instruct, "Rank by investment usefulness.")
        self.assertTrue(settings.rerank_return_documents)
        self.assertEqual(settings.retrieval_bm25_candidates, 12)
        self.assertEqual(settings.retrieval_vector_candidates, 16)
        self.assertEqual(settings.retrieval_rerank_candidates, 18)
        self.assertEqual(settings.answer_model, "answer-test")
        self.assertEqual(settings.answer_temperature, 0.1)
        self.assertEqual(settings.answer_timeout_seconds, 90)
        self.assertEqual(settings.answer_max_items, 4)
        self.assertEqual(settings.answer_max_cards_per_item, 2)
        self.assertEqual(settings.answer_backend, "codex_subagent")
        self.assertEqual(settings.normalize_backend, "codex_subagent")
        self.assertEqual(settings.codex_bin, "/usr/local/bin/codex")
        self.assertEqual(settings.codex_model, "gpt-5.5-test")
        self.assertEqual(settings.codex_reasoning_effort, "xhigh")
        self.assertEqual(settings.codex_workers, 3)

    def test_invalid_normalize_backend_fails_fast(self) -> None:
        with TemporaryDirectory() as tempdir:
            with self.assertRaisesRegex(ValueError, "KB_NORMALIZE_BACKEND"):
                Settings.from_mapping(Path(tempdir), {"KB_NORMALIZE_BACKEND": "unknown"})

    def test_invalid_answer_backend_fails_fast(self) -> None:
        with TemporaryDirectory() as tempdir:
            with self.assertRaisesRegex(ValueError, "KB_ANSWER_BACKEND"):
                Settings.from_mapping(Path(tempdir), {"KB_ANSWER_BACKEND": "unknown"})

    def test_settings_can_load_from_mapping_without_environment_mutation(self) -> None:
        with TemporaryDirectory() as tempdir:
            with patch.dict(os.environ, {"KB_LLM_MODEL": "env-model"}, clear=True):
                settings = Settings.from_mapping(Path(tempdir), {"KB_LLM_MODEL": "mapped-model"})

                self.assertEqual(settings.llm_model, "mapped-model")
                self.assertEqual(os.environ["KB_LLM_MODEL"], "env-model")


if __name__ == "__main__":
    unittest.main()
