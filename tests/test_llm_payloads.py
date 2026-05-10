from __future__ import annotations

from personal_kb.llm_payloads import build_chat_completion_payload


def test_qwen_payload_includes_enable_thinking_by_default() -> None:
    payload = build_chat_completion_payload(
        model="qwen3.5-plus",
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.0,
    )

    assert payload["enable_thinking"] is False


def test_qwq_payload_includes_explicit_enable_thinking() -> None:
    payload = build_chat_completion_payload(
        model="qwq-plus",
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.0,
        enable_thinking=True,
    )

    assert payload["enable_thinking"] is True


def test_openai_payload_omits_qwen_specific_enable_thinking() -> None:
    payload = build_chat_completion_payload(
        model="gpt-4.1",
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.0,
        enable_thinking=True,
    )

    assert "enable_thinking" not in payload
