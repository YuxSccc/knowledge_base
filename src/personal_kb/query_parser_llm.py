from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .config import AppPaths, Settings
from .db import Database
from .llm_payloads import build_chat_completion_payload
from .query_catalog import build_query_parser_catalog
from .query_schema import QUERY_TIME_ZONE, CanonicalQuery
from .query_schema_prompt import one_shot_parser_prompt, parser_system_prompt


def normalize_llm_base_url(base_url: str) -> str:
    normalized = base_url.strip().rstrip("/")
    if not normalized:
        raise RuntimeError("KB_LLM_BASE_URL is required for query schema parsing")
    if normalized.endswith("/chat/completions"):
        return normalized[: -len("/chat/completions")]
    return normalized


def extract_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if raw.startswith("```"):
        lines = [line for line in raw.splitlines() if not line.strip().startswith("```")]
        raw = "\n".join(lines).strip()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("LLM output must be a JSON object")
    return payload


@dataclass(frozen=True)
class QueryParserLLMConfig:
    model: str
    temperature: float
    enable_thinking: bool
    timeout_seconds: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "QueryParserLLMConfig":
        return cls(
            model=os.environ.get("KB_QUERY_PARSER_MODEL", settings.llm_model).strip() or settings.llm_model,
            temperature=float(os.environ.get("KB_QUERY_PARSER_TEMPERATURE", str(settings.llm_temperature))),
            enable_thinking=os.environ.get("KB_QUERY_PARSER_ENABLE_THINKING", "").strip().lower() in {"1", "true", "yes"},
            timeout_seconds=int(os.environ.get("KB_QUERY_PARSER_TIMEOUT_SECONDS", str(settings.llm_timeout_seconds))),
        )


@dataclass(frozen=True)
class QuerySchemaParseArtifact:
    query: str
    validated_schema: dict[str, Any]
    raw_schema: dict[str, Any]
    raw_text: str
    request_payload: dict[str, Any]
    response_payload: dict[str, Any]
    catalog: dict[str, Any]
    selection_manifest: dict[str, Any]
    parser_config: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "validated_schema": self.validated_schema,
            "raw_schema": self.raw_schema,
            "raw_text": self.raw_text,
            "request_payload": self.request_payload,
            "response_payload": self.response_payload,
            "catalog": self.catalog,
            "selection_manifest": self.selection_manifest,
            "parser_config": self.parser_config,
        }


class RemoteOneShotQuerySchemaParser:
    def __init__(
        self,
        *,
        root: Path,
        paths: AppPaths | None = None,
        settings: Settings | None = None,
        parser_config: QueryParserLLMConfig | None = None,
    ) -> None:
        self.root = root
        self.paths = paths or AppPaths.from_root(root)
        self.settings = settings or Settings.from_env(root)
        self.parser_config = parser_config or QueryParserLLMConfig.from_settings(self.settings)

    def export_catalog(self) -> tuple[dict[str, Any], dict[str, Any]]:
        db = Database(self.paths.meta_db)
        try:
            catalog, manifest = build_query_parser_catalog(db)
        finally:
            db.close()
        catalog_payload = catalog.to_dict()
        catalog_payload["runtime_context"] = {
            "current_date": datetime.now(QUERY_TIME_ZONE).date().isoformat(),
            "corpus_published_at_range": (manifest.get("queryable_item_pool") or {}).get("published_at_range") or {},
        }
        return catalog_payload, manifest

    def parse(self, query: str) -> QuerySchemaParseArtifact:
        query_text = str(query or "").strip()
        if not query_text:
            raise ValueError("query text is required")
        if not self.settings.llm_api_key:
            raise RuntimeError("KB_LLM_API_KEY is required for query schema parsing")

        catalog_payload, manifest = self.export_catalog()
        system_prompt = parser_system_prompt()
        user_prompt = one_shot_parser_prompt(query=query_text, catalog_payload=catalog_payload)
        request_payload = build_chat_completion_payload(
            model=self.parser_config.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=self.parser_config.temperature,
            enable_thinking=self.parser_config.enable_thinking,
        )
        response = httpx.post(
            f"{normalize_llm_base_url(self.settings.llm_base_url)}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json=request_payload,
            timeout=self.parser_config.timeout_seconds,
        )
        response.raise_for_status()
        response_payload = response.json()
        raw_text = str((((response_payload.get("choices") or [{}])[0]).get("message") or {}).get("content") or "").strip()
        raw_schema = extract_json_object(raw_text)
        validated = CanonicalQuery.from_dict(raw_schema)
        return QuerySchemaParseArtifact(
            query=query_text,
            validated_schema=validated.to_dict(),
            raw_schema=raw_schema,
            raw_text=raw_text,
            request_payload=request_payload,
            response_payload=response_payload,
            catalog=catalog_payload,
            selection_manifest=manifest,
            parser_config={
                "model": self.parser_config.model,
                "temperature": self.parser_config.temperature,
                "enable_thinking": self.parser_config.enable_thinking,
                "timeout_seconds": self.parser_config.timeout_seconds,
            },
        )
