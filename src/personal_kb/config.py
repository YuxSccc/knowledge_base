from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


DEFAULT_LLM_MODEL = "qwen3.8-flash"
DEFAULT_VISUAL_MODEL = "qwen3.7-flash"
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"


@dataclass(frozen=True)
class AppPaths:
    root: Path
    data_dir: Path
    items_dir: Path
    tool_cache_dir: Path
    meta_db: Path

    @classmethod
    def from_root(cls, root: Path) -> "AppPaths":
        data_dir = root / "data"
        return cls(
            root=root,
            data_dir=data_dir,
            items_dir=data_dir / "items",
            tool_cache_dir=data_dir / "tool_cache",
            meta_db=data_dir / "meta.sqlite",
        )

    def ensure(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.items_dir.mkdir(parents=True, exist_ok=True)
        self.tool_cache_dir.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class Settings:
    bbdown_path: Path | None
    ffmpeg_path: str
    ffprobe_path: str
    asr_model: str
    asr_device: str
    asr_compute_type: str
    asr_beam_size: int
    asr_vad_filter: bool
    sparse_timestamp_seconds: int
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_temperature: float
    llm_timeout_seconds: int
    llm_batch_completion_window: str
    llm_debug_prompt: str
    zsxq_access_token: str
    zsxq_user_agent: str
    es_url: str = "http://127.0.0.1:9200"
    es_api_key: str = ""
    es_username: str = ""
    es_password: str = ""
    es_index: str = "personal_kb_topic_cards"
    es_text_analyzer: str = "smartcn"
    es_timeout_seconds: int = 30
    embedding_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-v4"
    embedding_dimension: int = 1024
    embedding_batch_size: int = 10
    embedding_timeout_seconds: int = 60
    rerank_url: str = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    rerank_api_key: str = ""
    rerank_model: str = "qwen3-rerank"
    rerank_top_n: int = 30
    rerank_instruct: str = "Given a user query for a personal investment knowledge base, rank the candidate notes by whether they directly answer the query."
    rerank_return_documents: bool = False
    rerank_timeout_seconds: int = 60
    retrieval_bm25_candidates: int = 30
    retrieval_vector_candidates: int = 30
    retrieval_rerank_candidates: int = 30
    answer_model: str = DEFAULT_LLM_MODEL
    answer_temperature: float = 0.2
    answer_timeout_seconds: int = 180
    answer_max_items: int = 6
    answer_max_cards_per_item: int = 3
    answer_backend: str = "openai_compatible"
    normalize_backend: str = "openai_compatible"
    normalize_chunk_chars: int = 48000
    codex_bin: str = "codex"
    codex_model: str = DEFAULT_CODEX_MODEL
    codex_reasoning_effort: str = "high"
    codex_workers: int = 8
    visual_enabled: bool = True
    visual_scene_thresholds: tuple[float, ...] = (0.08, 0.12, 0.18)
    visual_max_frames_per_hour: int = 180
    visual_max_frames_per_minute: int = 6
    visual_ocr_workers: int = 2
    visual_frame_selection_model: str = DEFAULT_VISUAL_MODEL
    visual_vision_model: str = DEFAULT_VISUAL_MODEL
    visual_target_prompt_tokens: int = 100000
    visual_max_select_per_full_budget: int = 15

    @classmethod
    def from_env(cls, root: Path) -> "Settings":
        return cls.from_mapping(root, os.environ)

    @classmethod
    def from_mapping(cls, root: Path, values: Mapping[str, str]) -> "Settings":
        bbdown_path_value = values.get("KB_BBDOWN_PATH", "").strip()
        default_llm_base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
        llm_base_url = values.get("KB_LLM_BASE_URL", "").strip().rstrip("/") or default_llm_base_url
        llm_api_key = values.get("KB_LLM_API_KEY", "").strip()
        llm_model = values.get("KB_LLM_MODEL", DEFAULT_LLM_MODEL).strip()
        embedding_base_url = values.get(
            "KB_EMBEDDING_BASE_URL",
            llm_base_url,
        ).strip().rstrip("/")
        embedding_api_key = values.get("KB_EMBEDDING_API_KEY", llm_api_key).strip()
        rerank_api_key = values.get("KB_RERANK_API_KEY", llm_api_key).strip()
        normalize_backend = values.get("KB_NORMALIZE_BACKEND", "openai_compatible").strip()
        if normalize_backend not in {"openai_compatible", "codex_subagent"}:
            raise ValueError(
                "KB_NORMALIZE_BACKEND must be one of: openai_compatible, codex_subagent"
            )
        answer_backend = values.get("KB_ANSWER_BACKEND", "openai_compatible").strip()
        if answer_backend not in {"openai_compatible", "codex_subagent"}:
            raise ValueError("KB_ANSWER_BACKEND must be one of: openai_compatible, codex_subagent")
        return cls(
            bbdown_path=Path(bbdown_path_value).expanduser().resolve() if bbdown_path_value else None,
            ffmpeg_path=values.get("KB_FFMPEG_PATH", "ffmpeg"),
            ffprobe_path=values.get("KB_FFPROBE_PATH", "ffprobe"),
            asr_model=values.get("KB_ASR_MODEL", "turbo"),
            asr_device=values.get("KB_ASR_DEVICE", "cuda"),
            asr_compute_type=values.get("KB_ASR_COMPUTE_TYPE", "float16"),
            asr_beam_size=int(values.get("KB_ASR_BEAM_SIZE", "5")),
            asr_vad_filter=values.get("KB_ASR_VAD_FILTER", "1").lower() not in {"0", "false", "no"},
            sparse_timestamp_seconds=int(values.get("KB_SPARSE_TIMESTAMP_SECONDS", "30")),
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            llm_model=llm_model,
            llm_temperature=float(values.get("KB_LLM_TEMPERATURE", "0.0")),
            llm_timeout_seconds=int(values.get("KB_LLM_TIMEOUT_SECONDS", "600")),
            llm_batch_completion_window=values.get("KB_LLM_BATCH_COMPLETION_WINDOW", "24h").strip(),
            llm_debug_prompt=values.get("KB_LLM_DEBUG_PROMPT", "").strip(),
            zsxq_access_token=values.get("KB_ZSXQ_ACCESS_TOKEN", "").strip(),
            zsxq_user_agent=values.get("KB_ZSXQ_USER_AGENT", "").strip(),
            es_url=values.get("KB_ES_URL", "http://127.0.0.1:9200").strip().rstrip("/"),
            es_api_key=values.get("KB_ES_API_KEY", "").strip(),
            es_username=values.get("KB_ES_USERNAME", "").strip(),
            es_password=values.get("KB_ES_PASSWORD", "").strip(),
            es_index=values.get("KB_ES_INDEX", "personal_kb_topic_cards").strip(),
            es_text_analyzer=values.get("KB_ES_TEXT_ANALYZER", "smartcn").strip(),
            es_timeout_seconds=int(values.get("KB_ES_TIMEOUT_SECONDS", "30")),
            embedding_base_url=embedding_base_url,
            embedding_api_key=embedding_api_key,
            embedding_model=values.get("KB_EMBEDDING_MODEL", "text-embedding-v4").strip(),
            embedding_dimension=int(values.get("KB_EMBEDDING_DIMENSION", "1024")),
            embedding_batch_size=int(values.get("KB_EMBEDDING_BATCH_SIZE", "10")),
            embedding_timeout_seconds=int(values.get("KB_EMBEDDING_TIMEOUT_SECONDS", "60")),
            rerank_url=values.get(
                "KB_RERANK_URL",
                "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
            ).strip(),
            rerank_api_key=rerank_api_key,
            rerank_model=values.get("KB_RERANK_MODEL", "qwen3-rerank").strip(),
            rerank_top_n=int(values.get("KB_RERANK_TOP_N", "30")),
            rerank_instruct=values.get(
                "KB_RERANK_INSTRUCT",
                "Given a user query for a personal investment knowledge base, rank the candidate notes by whether they directly answer the query.",
            ).strip(),
            rerank_return_documents=values.get("KB_RERANK_RETURN_DOCUMENTS", "0").lower()
            not in {"0", "false", "no"},
            rerank_timeout_seconds=int(values.get("KB_RERANK_TIMEOUT_SECONDS", "60")),
            retrieval_bm25_candidates=int(values.get("KB_RETRIEVAL_BM25_CANDIDATES", "30")),
            retrieval_vector_candidates=int(values.get("KB_RETRIEVAL_VECTOR_CANDIDATES", "30")),
            retrieval_rerank_candidates=int(values.get("KB_RETRIEVAL_RERANK_CANDIDATES", "30")),
            answer_model=values.get("KB_ANSWER_MODEL", llm_model).strip(),
            answer_temperature=float(values.get("KB_ANSWER_TEMPERATURE", "0.2")),
            answer_timeout_seconds=int(values.get("KB_ANSWER_TIMEOUT_SECONDS", str(values.get("KB_LLM_TIMEOUT_SECONDS", "180")))),
            answer_max_items=int(values.get("KB_ANSWER_MAX_ITEMS", "6")),
            answer_max_cards_per_item=int(values.get("KB_ANSWER_MAX_CARDS_PER_ITEM", "3")),
            answer_backend=answer_backend,
            normalize_backend=normalize_backend,
            normalize_chunk_chars=int(values.get("KB_NORMALIZE_CHUNK_CHARS", "48000")),
            codex_bin=values.get("KB_CODEX_BIN", "codex").strip(),
            codex_model=values.get("KB_CODEX_MODEL", DEFAULT_CODEX_MODEL).strip(),
            codex_reasoning_effort=values.get("KB_CODEX_REASONING_EFFORT", "high").strip(),
            codex_workers=max(1, int(values.get("KB_CODEX_WORKERS", "8"))),
            visual_enabled=values.get("KB_VISUAL_ENABLED", "1").lower() not in {"0", "false", "no"},
            visual_scene_thresholds=_parse_float_tuple(values.get("KB_VISUAL_SCENE_THRESHOLDS", "0.08,0.12,0.18")),
            visual_max_frames_per_hour=int(values.get("KB_VISUAL_MAX_FRAMES_PER_HOUR", "180")),
            visual_max_frames_per_minute=int(values.get("KB_VISUAL_MAX_FRAMES_PER_MINUTE", "6")),
            visual_ocr_workers=_default_visual_ocr_workers(values.get("KB_VISUAL_OCR_WORKERS")),
            visual_frame_selection_model=values.get("KB_VISUAL_FRAME_SELECTION_MODEL", DEFAULT_VISUAL_MODEL).strip(),
            visual_vision_model=values.get("KB_VISUAL_VISION_MODEL", DEFAULT_VISUAL_MODEL).strip(),
            visual_target_prompt_tokens=int(values.get("KB_VISUAL_TARGET_PROMPT_TOKENS", "100000")),
            visual_max_select_per_full_budget=int(values.get("KB_VISUAL_MAX_SELECT_PER_FULL_BUDGET", "15")),
        )


def _parse_float_tuple(value: str) -> tuple[float, ...]:
    result = tuple(float(part.strip()) for part in value.split(",") if part.strip())
    return result or (0.08, 0.12, 0.18)


def _default_visual_ocr_workers(value: str | None) -> int:
    if value and value.strip():
        return max(1, int(value))
    cpu_count = os.cpu_count() or 2
    return min(4, max(1, cpu_count // 2))
