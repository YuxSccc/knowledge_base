from __future__ import annotations

from typing import Any


def build_chat_completion_payload(
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    enable_thinking: bool | None = None,
) -> dict[str, Any]:
    """Build an OpenAI-compatible chat completion body.

    DashScope's Qwen-compatible endpoint accepts `enable_thinking`, but
    standard OpenAI-compatible providers may reject unknown fields. Keep the
    provider-specific flag scoped to Qwen/QwQ model names.
    """

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if _supports_enable_thinking(model):
        payload["enable_thinking"] = bool(enable_thinking) if enable_thinking is not None else False
    return payload


def _supports_enable_thinking(model: str) -> bool:
    normalized = str(model or "").casefold()
    return normalized.startswith("qwen") or normalized.startswith("qwq")
