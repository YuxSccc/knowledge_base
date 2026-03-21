from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    root: Path
    data_dir: Path
    items_dir: Path
    tool_cache_dir: Path
    qdrant_dir: Path
    meta_db: Path

    @classmethod
    def from_root(cls, root: Path) -> "AppPaths":
        data_dir = root / "data"
        return cls(
            root=root,
            data_dir=data_dir,
            items_dir=data_dir / "items",
            tool_cache_dir=data_dir / "tool_cache",
            qdrant_dir=data_dir / "qdrant",
            meta_db=data_dir / "meta.sqlite",
        )

    def ensure(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.items_dir.mkdir(parents=True, exist_ok=True)
        self.tool_cache_dir.mkdir(parents=True, exist_ok=True)
        self.qdrant_dir.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class Settings:
    bbdown_path: Path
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
    llm_timeout_seconds: int
    embedding_model: str
    embedding_device: str
    embedding_query_instruction: str
    embedding_document_instruction: str
    qdrant_collection: str
    default_search_months: int

    @classmethod
    def from_env(cls, root: Path) -> "Settings":
        return cls(
            bbdown_path=Path(os.environ.get("KB_BBDOWN_PATH", root / "BBDown")),
            ffmpeg_path=os.environ.get("KB_FFMPEG_PATH", "ffmpeg"),
            ffprobe_path=os.environ.get("KB_FFPROBE_PATH", "ffprobe"),
            asr_model=os.environ.get("KB_ASR_MODEL", "turbo"),
            asr_device=os.environ.get("KB_ASR_DEVICE", "cuda"),
            asr_compute_type=os.environ.get("KB_ASR_COMPUTE_TYPE", "float16"),
            asr_beam_size=int(os.environ.get("KB_ASR_BEAM_SIZE", "5")),
            asr_vad_filter=os.environ.get("KB_ASR_VAD_FILTER", "1").lower() not in {"0", "false", "no"},
            sparse_timestamp_seconds=int(os.environ.get("KB_SPARSE_TIMESTAMP_SECONDS", "20")),
            llm_base_url=os.environ.get("KB_LLM_BASE_URL", "").strip(),
            llm_api_key=os.environ.get("KB_LLM_API_KEY", "").strip(),
            llm_model=os.environ.get("KB_LLM_MODEL", "qwen3.5-plus").strip(),
            llm_timeout_seconds=int(os.environ.get("KB_LLM_TIMEOUT_SECONDS", "180")),
            embedding_model=os.environ.get("KB_EMBEDDING_MODEL", "Qwen/Qwen3-Embedding-0.6B").strip(),
            embedding_device=os.environ.get("KB_EMBEDDING_DEVICE", "cpu").strip(),
            embedding_query_instruction=os.environ.get(
                "KB_EMBEDDING_QUERY_INSTRUCTION",
                "query: ",
            ),
            embedding_document_instruction=os.environ.get(
                "KB_EMBEDDING_DOCUMENT_INSTRUCTION",
                "document: ",
            ),
            qdrant_collection=os.environ.get("KB_QDRANT_COLLECTION", "kb_units").strip(),
            default_search_months=int(os.environ.get("KB_DEFAULT_SEARCH_MONTHS", "3")),
        )
