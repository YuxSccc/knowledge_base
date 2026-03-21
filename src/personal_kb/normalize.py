from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import httpx

from .config import AppPaths, Settings
from .db import Database
from .note_adapter import canonicalize_structured_note
from .storage import item_paths, stable_id, write_json
from .utils import utc_now_iso

logger = logging.getLogger(__name__)

PROMPT_PLACEHOLDER = "<在这里粘贴 transcript_sparse.md、transcript.md 或 transcript.txt 全文>"


def extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found in model response")
    return json.loads(cleaned[start : end + 1])


class NormalizationService:
    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db

    def normalize_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self._validate_config()
        results: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item["item_id"])
            existing = self.db.get_normalized_note(item_id)
            file_path = item_paths(self.paths, item_id).normalized_dir / "structured_note.json"
            if existing and existing.get("status") == "succeeded" and file_path.exists():
                results.append({"item_id": item_id, "status": "skipped", "reason": "already_normalized"})
                continue
            try:
                note = self._normalize_item(item)
                results.append({"item_id": item_id, "status": "normalized", "provider": note["provider"], "model": note["model_name"]})
            except Exception as exc:  # noqa: BLE001
                logger.exception("normalize failed item_id=%s", item_id)
                generated_at = utc_now_iso()
                self.db.upsert_normalized_note(
                    {
                        "note_id": stable_id("note", item_id),
                        "item_id": item_id,
                        "provider": "openai_compatible",
                        "model_name": self.settings.llm_model,
                        "status": "failed",
                        "note_json": {},
                        "generated_at": generated_at,
                        "updated_at": generated_at,
                        "error_text": str(exc),
                    }
                )
                results.append({"item_id": item_id, "status": "failed", "error": str(exc)})
        return results

    def delete_notes(self, item_ids: list[str]) -> dict[str, Any]:
        removed = 0
        for item_id in item_ids:
            paths = item_paths(self.paths, item_id)
            for name in ["structured_note.json", "raw_model_output.json"]:
                target = paths.normalized_dir / name
                if target.exists():
                    target.unlink()
            if self.db.get_normalized_note(item_id):
                self.db.delete_normalized_note(item_id)
                removed += 1
        return {"status": "deleted", "item_ids": item_ids, "count": removed}

    def _normalize_item(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        transcript_path = paths.extracted_dir / "transcript_sparse.md"
        if not transcript_path.exists():
            raise FileNotFoundError(f"missing transcript file: {transcript_path}")
        prompt_template = (self.root / "prompt2").read_text(encoding="utf-8")
        transcript_text = transcript_path.read_text(encoding="utf-8")
        prompt_text = prompt_template.replace(PROMPT_PLACEHOLDER, transcript_text)
        raw_response = self._chat_completion(prompt_text)
        parsed = extract_json_object(raw_response)
        generated_at = utc_now_iso()
        canonical = canonicalize_structured_note(parsed, item=item, generated_at=generated_at)
        write_json(paths.normalized_dir / "structured_note.json", canonical)
        write_json(
            paths.normalized_dir / "raw_model_output.json",
            {
                "provider": "openai_compatible",
                "model": self.settings.llm_model,
                "generated_at": generated_at,
                "response_text": raw_response,
            },
        )
        note_row = {
            "note_id": stable_id("note", item_id),
            "item_id": item_id,
            "provider": "openai_compatible",
            "model_name": self.settings.llm_model,
            "status": "succeeded",
            "note_json": canonical,
            "generated_at": generated_at,
            "updated_at": generated_at,
            "error_text": None,
        }
        self.db.upsert_normalized_note(note_row)
        return note_row

    def _chat_completion(self, prompt_text: str) -> str:
        response = httpx.post(
            self._chat_completions_url(),
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.llm_model,
                "messages": [
                    {"role": "user", "content": prompt_text},
                ],
                "temperature": 0.0,
            },
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        try:
            return str(payload["choices"][0]["message"]["content"])
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"unexpected normalize response shape: {payload}") from exc

    def _chat_completions_url(self) -> str:
        base_url = self.settings.llm_base_url.rstrip("/")
        if not base_url:
            raise RuntimeError("KB_LLM_BASE_URL is not configured")
        if base_url.endswith("/chat/completions"):
            return base_url
        if base_url.endswith("/v1"):
            return f"{base_url}/chat/completions"
        return f"{base_url}/v1/chat/completions"

    def _validate_config(self) -> None:
        if not self.settings.llm_base_url:
            raise RuntimeError("KB_LLM_BASE_URL is required for kb normalize")
        if not self.settings.llm_api_key:
            raise RuntimeError("KB_LLM_API_KEY is required for kb normalize")
