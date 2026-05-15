from __future__ import annotations

from .llm_client import OpenAICompatibleLLMClient
from .backends import StageExecutionResult, StageRunner, build_stage_runner
from .prompts import build_stage1_prompt, build_stage2_prompt
from .text_chunks import normalize_input_path, sanitize_source_text_for_prompt, sha256_text, split_text
from .types import BATCH_TOOL_DIR, PROMPT_PLACEHOLDER, STAGE1_TEXT, STAGE2_MERGE

__all__ = [
    "BATCH_TOOL_DIR",
    "OpenAICompatibleLLMClient",
    "PROMPT_PLACEHOLDER",
    "STAGE1_TEXT",
    "STAGE2_MERGE",
    "StageExecutionResult",
    "StageRunner",
    "build_stage1_prompt",
    "build_stage2_prompt",
    "build_stage_runner",
    "normalize_input_path",
    "sanitize_source_text_for_prompt",
    "sha256_text",
    "split_text",
]
