from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from .config import LLM_BACKENDS


SETTINGS_CATALOG: list[dict[str, Any]] = [
    {"key": "KB_LLM_BASE_URL", "label": "LLM Base URL", "group": "LLM", "is_secret": False, "settings_attr": "llm_base_url"},
    {"key": "KB_LLM_API_KEY", "label": "LLM API Key", "group": "LLM", "is_secret": True, "settings_attr": "llm_api_key"},
    {"key": "KB_LLM_MODEL", "label": "LLM Model", "group": "LLM", "is_secret": False, "settings_attr": "llm_model"},
    {"key": "KB_LLM_TEMPERATURE", "label": "LLM Temperature", "group": "LLM", "is_secret": False, "settings_attr": "llm_temperature"},
    {"key": "KB_LLM_TIMEOUT_SECONDS", "label": "LLM Timeout Seconds", "group": "LLM", "is_secret": False, "settings_attr": "llm_timeout_seconds"},
    {"key": "KB_ANSWER_BACKEND", "label": "Answer Backend", "group": "Answer", "is_secret": False, "settings_attr": "answer_backend"},
    {"key": "KB_ANSWER_MODEL", "label": "Answer Model", "group": "Answer", "is_secret": False, "settings_attr": "answer_model"},
    {"key": "KB_ANSWER_TEMPERATURE", "label": "Answer Temperature", "group": "Answer", "is_secret": False, "settings_attr": "answer_temperature"},
    {"key": "KB_ANSWER_TIMEOUT_SECONDS", "label": "Answer Timeout Seconds", "group": "Answer", "is_secret": False, "settings_attr": "answer_timeout_seconds"},
    {"key": "KB_ANSWER_MAX_ITEMS", "label": "Answer Max Items", "group": "Answer", "is_secret": False, "settings_attr": "answer_max_items"},
    {
        "key": "KB_ANSWER_MAX_CARDS_PER_ITEM",
        "label": "Answer Max Cards Per Item",
        "group": "Answer",
        "is_secret": False,
        "settings_attr": "answer_max_cards_per_item",
    },
    {"key": "KB_NORMALIZE_BACKEND", "label": "Normalize Backend", "group": "Normalize", "is_secret": False, "settings_attr": "normalize_backend"},
    {"key": "KB_CODEX_BIN", "label": "Codex CLI", "group": "Normalize", "is_secret": False, "settings_attr": "codex_bin"},
    {"key": "KB_CODEX_MODEL", "label": "Codex Model", "group": "Normalize", "is_secret": False, "settings_attr": "codex_model"},
    {
        "key": "KB_CODEX_REASONING_EFFORT",
        "label": "Codex Reasoning Effort",
        "group": "Normalize",
        "is_secret": False,
        "settings_attr": "codex_reasoning_effort",
    },
    {"key": "KB_CODEX_WORKERS", "label": "Codex Workers", "group": "Normalize", "is_secret": False, "settings_attr": "codex_workers"},
    {"key": "KB_EMBEDDING_BASE_URL", "label": "Embedding Base URL", "group": "Embedding", "is_secret": False, "settings_attr": "embedding_base_url"},
    {"key": "KB_EMBEDDING_API_KEY", "label": "Embedding API Key", "group": "Embedding", "is_secret": True, "settings_attr": "embedding_api_key"},
    {"key": "KB_EMBEDDING_MODEL", "label": "Embedding Model", "group": "Embedding", "is_secret": False, "settings_attr": "embedding_model"},
    {"key": "KB_EMBEDDING_DIMENSION", "label": "Embedding Dimension", "group": "Embedding", "is_secret": False, "settings_attr": "embedding_dimension"},
    {"key": "KB_RERANK_API_KEY", "label": "Rerank API Key", "group": "Rerank", "is_secret": True, "settings_attr": "rerank_api_key"},
    {"key": "KB_RERANK_MODEL", "label": "Rerank Model", "group": "Rerank", "is_secret": False, "settings_attr": "rerank_model"},
    {"key": "KB_RERANK_TOP_N", "label": "Rerank Top N", "group": "Rerank", "is_secret": False, "settings_attr": "rerank_top_n"},
    {"key": "KB_ES_URL", "label": "Elasticsearch URL", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_url"},
    {"key": "KB_ES_INDEX", "label": "Elasticsearch Index", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_index"},
    {"key": "KB_ES_TEXT_ANALYZER", "label": "Elasticsearch Text Analyzer", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_text_analyzer"},
    {"key": "KB_ES_USERNAME", "label": "Elasticsearch Username", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_username"},
    {"key": "KB_ES_PASSWORD", "label": "Elasticsearch Password", "group": "Elasticsearch", "is_secret": True, "settings_attr": "es_password"},
    {"key": "KB_ZSXQ_ACCESS_TOKEN", "label": "知识星球 Access Token", "group": "Sources", "is_secret": True, "settings_attr": "zsxq_access_token"},
    {"key": "KB_ASR_MODEL", "label": "ASR Model", "group": "ASR", "is_secret": False, "settings_attr": "asr_model"},
    {"key": "KB_ASR_DEVICE", "label": "ASR Device", "group": "ASR", "is_secret": False, "settings_attr": "asr_device"},
    {"key": "KB_ASR_COMPUTE_TYPE", "label": "ASR Compute Type", "group": "ASR", "is_secret": False, "settings_attr": "asr_compute_type"},
    {"key": "KB_VISUAL_MAX_FRAMES_PER_HOUR", "label": "Visual Frames Per Hour", "group": "Visual", "is_secret": False, "settings_attr": "visual_max_frames_per_hour"},
    {"key": "KB_VISUAL_MAX_FRAMES_PER_MINUTE", "label": "Visual Frames Per Minute", "group": "Visual", "is_secret": False, "settings_attr": "visual_max_frames_per_minute"},
    {"key": "KB_VISUAL_FRAME_SELECTION_MODEL", "label": "Frame Selection Model", "group": "Visual", "is_secret": False, "settings_attr": "visual_frame_selection_model"},
    {"key": "KB_VISUAL_VISION_MODEL", "label": "Vision Model", "group": "Visual", "is_secret": False, "settings_attr": "visual_vision_model"},
]

SETTINGS_BY_KEY = {spec["key"]: spec for spec in SETTINGS_CATALOG}

_INTEGER_RANGES = {
    "KB_LLM_TIMEOUT_SECONDS": (1, 86400),
    "KB_ANSWER_TIMEOUT_SECONDS": (1, 86400),
    "KB_ANSWER_MAX_ITEMS": (1, 1000),
    "KB_ANSWER_MAX_CARDS_PER_ITEM": (1, 1000),
    "KB_CODEX_WORKERS": (1, 128),
    "KB_EMBEDDING_DIMENSION": (1, 4096),
    "KB_RERANK_TOP_N": (1, 1000),
    "KB_VISUAL_MAX_FRAMES_PER_HOUR": (1, 216000),
    "KB_VISUAL_MAX_FRAMES_PER_MINUTE": (1, 3600),
}
_TEMPERATURE_KEYS = {"KB_LLM_TEMPERATURE", "KB_ANSWER_TEMPERATURE"}
_CHOICES = {
    "KB_ANSWER_BACKEND": LLM_BACKENDS,
    "KB_NORMALIZE_BACKEND": LLM_BACKENDS,
    "KB_CODEX_REASONING_EFFORT": ("none", "minimal", "low", "medium", "high", "xhigh"),
    "KB_ASR_DEVICE": ("auto", "cpu", "cuda"),
    "KB_ASR_COMPUTE_TYPE": (
        "auto", "default", "float32", "float16", "bfloat16",
        "int8", "int8_float32", "int8_float16", "int8_bfloat16", "int16",
    ),
}
_URL_KEYS = {"KB_LLM_BASE_URL", "KB_EMBEDDING_BASE_URL", "KB_ES_URL"}


def settings_catalog_keys() -> set[str]:
    return set(SETTINGS_BY_KEY)


def validate_setting_value(key: str, value: str) -> None:
    if key in _INTEGER_RANGES:
        minimum, maximum = _INTEGER_RANGES[key]
        message = f"{key} must be a whole number between {minimum} and {maximum}"
        try:
            number = int(value)
        except ValueError:
            raise ValueError(message) from None
        if not minimum <= number <= maximum:
            raise ValueError(message)
    elif key in _TEMPERATURE_KEYS:
        message = f"{key} must be a number between 0 and 2"
        try:
            temperature = float(value)
        except ValueError:
            raise ValueError(message) from None
        if not 0 <= temperature <= 2:
            raise ValueError(message)
    elif key in _CHOICES and value not in _CHOICES[key]:
        raise ValueError(f"{key} must be one of {', '.join(_CHOICES[key])}")
    elif key in _URL_KEYS and value:
        message = f"{key} must be an HTTP or HTTPS URL with a host"
        try:
            url = urlsplit(value)
            port = url.port
        except ValueError:
            raise ValueError(message) from None
        if url.scheme not in {"http", "https"} or not url.hostname or port == 0 or any(ch.isspace() for ch in value):
            raise ValueError(message)
