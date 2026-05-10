from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx

from ..config import Settings
from ..llm_payloads import build_chat_completion_payload

logger = logging.getLogger(__name__)


class OpenAICompatibleLLMClient:
    """Small HTTP client for chat completions and Batch File operations."""

    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings

    def chat_completion(self, prompt_text: str, *, model: str) -> dict[str, object]:
        response = httpx.post(
            f"{self.api_base_url()}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json=build_chat_completion_payload(
                model=model,
                messages=[{"role": "user", "content": prompt_text}],
                temperature=self.settings.llm_temperature,
            ),
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        logger.info(
            "normalize completion model=%s id=%s usage=%s",
            model,
            payload.get("id"),
            json.dumps(payload.get("usage", {}), ensure_ascii=False, sort_keys=True),
        )
        return payload

    def upload_batch_file(self, request_file: Path) -> str:
        with request_file.open("rb") as handle:
            response = httpx.post(
                f"{self.api_base_url()}/files",
                headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                data={"purpose": "batch"},
                files={"file": (request_file.name, handle, "application/jsonl")},
                timeout=self.settings.llm_timeout_seconds,
            )
        response.raise_for_status()
        payload = response.json()
        logger.info("normalize batch upload response=%s", json.dumps(payload, ensure_ascii=False))
        return str(payload["id"])

    def create_batch(self, input_file_id: str) -> dict[str, object]:
        response = httpx.post(
            f"{self.api_base_url()}/batches",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "input_file_id": input_file_id,
                "endpoint": "/v1/chat/completions",
                "completion_window": self.settings.llm_batch_completion_window,
            },
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        logger.info("normalize batch create response=%s", json.dumps(payload, ensure_ascii=False))
        return payload

    def get_batch(self, batch_id: str) -> dict[str, object]:
        response = httpx.get(
            f"{self.api_base_url()}/batches/{batch_id}",
            headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def download_file_text(self, file_id: str) -> str:
        response = httpx.get(
            f"{self.api_base_url()}/files/{file_id}/content",
            headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        return response.text

    def api_base_url(self) -> str:
        base_url = self.settings.llm_base_url.rstrip("/")
        if not base_url:
            raise RuntimeError("KB_LLM_BASE_URL is not configured")
        base_url = base_url.replace("://batch.dashscope.aliyuncs.com/", "://dashscope.aliyuncs.com/")
        if base_url.endswith("/chat/completions"):
            return base_url[: -len("/chat/completions")]
        if base_url.endswith("/v1"):
            return base_url
        return f"{base_url}/v1"
