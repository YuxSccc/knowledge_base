from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .config import AppPaths, Settings
from .db import Database
from .elasticsearch import ElasticsearchRetrievalService
from .llm_payloads import build_chat_completion_payload
from .normalization.backends import parse_codex_token_usage
from .query_parser_llm import normalize_llm_base_url
from .storage import stable_id
from .utils import utc_now_iso


def answer_system_prompt() -> str:
    return (
        "你是个人投研知识库的回答层。你的任务是基于检索证据回答用户问题。\n"
        "必须遵守：\n"
        "1. 只使用 evidence pack 中的信息，不要补充外部知识，不要猜测作者未表达的观点。\n"
        "2. 每个实质性判断后用 [E1]、[E2] 这样的证据编号引用来源。\n"
        "3. 如果证据不足，直接说明不足，并列出当前能确认的相关内容。\n"
        "4. 区分“直接回答问题的证据”和“背景/弱相关证据”。不要把弱相关证据说成直接结论。\n"
        "5. 用户问最近/上周/周报/几场分别说了什么时，优先按发布时间和 item 分组组织答案。\n"
        "6. 用户问某主题观点时，优先综合多个证据中的共同点、变化和分歧。\n"
        "7. 不输出投资建议口吻；只复述和整理知识库中作者的观点、计划、风险和观察项。\n"
        "8. evidence 中 item.creator 是作者，item.organizations 是所属组织/来源组织；用户问组织时，属于该 organization 的作者内容可以作为该组织证据，不要因为 creator 不是组织名就误判为无关。\n"
        "9. 回答使用中文，结构清晰，避免空泛套话。\n"
        "10. evidence 的 title/topic 如果是英文，不要原样作为正文标题；应根据 summary 用中文概括。专有名词、代码、英文缩写可以保留。\n"
        "11. 证据与来源不要使用 Markdown 表格，使用项目符号列表，避免表格渲染错误。"
    )


@dataclass(frozen=True)
class EvidencePack:
    evidence: list[dict[str, Any]]
    citations: list[dict[str, Any]]


class AnswerService:
    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.retrieval = ElasticsearchRetrievalService(root=root, paths=paths, settings=settings, db=db)

    def answer(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        retrieval_artifact = self.retrieval.retrieve(query, limit=limit)
        pack = self._build_evidence_pack(retrieval_artifact)
        request_payload = self._build_request_payload(
            query=query,
            retrieval_artifact=retrieval_artifact,
            pack=pack,
        )
        response_payload = self._call_llm(request_payload)
        answer_text = str(
            (((response_payload.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        ).strip()
        return {
            "query": query,
            "schema": retrieval_artifact.get("schema"),
            "answerability": retrieval_artifact.get("answerability"),
            "answer_markdown": answer_text,
            "citations": pack.citations,
            "retrieval": retrieval_artifact,
            "answer_request": self._redact_request_payload(request_payload),
            "answer_raw_response": response_payload,
        }

    def _call_llm(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.settings.answer_backend == "codex_subagent":
            return self._call_codex_answer(payload)
        if self.settings.answer_backend != "openai_compatible":
            raise RuntimeError(f"unsupported answer backend: {self.settings.answer_backend}")
        if not self.settings.llm_api_key:
            raise RuntimeError("KB_LLM_API_KEY is required for answer synthesis")
        response = httpx.post(
            f"{normalize_llm_base_url(self.settings.llm_base_url)}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=self.settings.answer_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def _call_codex_answer(self, payload: dict[str, Any]) -> dict[str, Any]:
        codex_bin = _resolve_codex_bin(self.settings.codex_bin)
        prompt_text = _codex_answer_prompt(payload)
        run_id = stable_id("codex_answer", f"{utc_now_iso()}:{prompt_text}", length=24)
        # Codex checks every parent of -o and rejects symlinks such as a relocated data directory.
        run_dir = self.paths.tool_cache_dir.resolve() / "codex_answer_runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        prompt_path = run_dir / "prompt.md"
        output_path = run_dir / "answer.md"
        prompt_path.write_text(prompt_text, encoding="utf-8")
        command = [
            codex_bin,
            "exec",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "-C",
            str(self.root),
            "-m",
            self.settings.codex_model,
            "-c",
            f'model_reasoning_effort="{self.settings.codex_reasoning_effort}"',
            "-o",
            str(output_path),
            "-",
        ]
        completed = subprocess.run(
            command,
            input=prompt_text,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=self.root,
            capture_output=True,
            timeout=self.settings.answer_timeout_seconds,
            check=False,
        )
        raw_text = output_path.read_text(encoding="utf-8") if output_path.exists() else completed.stdout
        if completed.returncode != 0:
            raise RuntimeError(
                f"codex answer failed exit={completed.returncode}: {completed.stderr.strip()[-1200:]}"
            )
        answer_text = _strip_markdown_fence(raw_text).strip()
        usage = parse_codex_token_usage(completed.stdout, completed.stderr, raw_text)
        metadata = {
            "provider": "codex_subagent",
            "model": f"codex_subagent:{self.settings.codex_model}",
            "codex_bin": codex_bin,
            "codex_reasoning_effort": self.settings.codex_reasoning_effort,
            "prompt_path": str(prompt_path),
            "raw_output_path": str(output_path),
            "prompt_chars": len(prompt_text),
            "estimated_prompt_tokens": max(1, len(prompt_text) // 4),
            "usage_estimated": not bool(usage),
        }
        return {
            "provider": "codex_subagent",
            "model": f"codex_subagent:{self.settings.codex_model}",
            "choices": [{"message": {"content": answer_text}}],
            "usage": usage,
            "metadata": metadata,
            "stdout_tail": completed.stdout[-2000:],
            "stderr_tail": completed.stderr[-2000:],
        }

    def _build_request_payload(
        self,
        *,
        query: str,
        retrieval_artifact: dict[str, Any],
        pack: EvidencePack,
    ) -> dict[str, Any]:
        user_payload = {
            "query": query,
            "canonical_query": retrieval_artifact.get("schema") or {},
            "answerability": retrieval_artifact.get("answerability") or {},
            "instructions": {
                "format": [
                    "先给一个 2-4 句的直接回答。",
                    "再按主题或来源分组列要点。",
                    "最后列出“证据与来源”，对应引用编号、标题、作者、发布时间。",
                    "证据与来源使用项目符号列表，不要使用 Markdown 表格。",
                    "如果 answerability 不是 ok，开头必须说明检索置信度问题。",
                ],
                "citation_style": "每条实质性判断后使用 [E1] 形式引用。",
            },
            "evidence": pack.evidence,
        }
        return build_chat_completion_payload(
            model=self.settings.answer_model,
            messages=[
                {"role": "system", "content": answer_system_prompt()},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False, indent=2)},
            ],
            temperature=self.settings.answer_temperature,
        )

    def _build_evidence_pack(self, retrieval_artifact: dict[str, Any]) -> EvidencePack:
        grouped = retrieval_artifact.get("grouped_hits") or []
        evidence: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        max_items = max(1, int(self.settings.answer_max_items))
        max_cards = self._max_cards_per_item(retrieval_artifact)
        evidence_index = 1
        for group in grouped[:max_items]:
            cards = group.get("cards") or []
            item_citation = {
                "item_id": group.get("item_id"),
                "title": group.get("title") or "",
                "creator": group.get("creator") or "",
                "organizations": group.get("organizations") or [],
                "published_at": group.get("published_at") or "",
                "source_url": group.get("source_url") or "",
            }
            for card in cards[:max_cards]:
                evidence_id = f"E{evidence_index}"
                citation = {
                    "id": evidence_id,
                    **item_citation,
                    "card_index": card.get("card_index"),
                    "topic": card.get("topic") or "",
                    "summary": card.get("summary") or "",
                    "score": card.get("score"),
                    "candidate_sources": card.get("candidate_sources") or [],
                }
                citations.append(citation)
                evidence.append(
                    {
                        "id": evidence_id,
                        "item": item_citation,
                        "card": {
                            "card_index": card.get("card_index"),
                            "topic": card.get("topic") or "",
                            "summary": card.get("summary") or "",
                            "types": (card.get("metadata") or {}).get("types") or [],
                            "canonical_terms": (card.get("metadata") or {}).get("canonical_terms") or [],
                            "surface_terms": (card.get("metadata") or {}).get("surface_terms") or [],
                            "matched_terms": card.get("matched_terms") or [],
                            "score": card.get("score"),
                            "candidate_sources": card.get("candidate_sources") or [],
                        },
                    }
                )
                evidence_index += 1
        return EvidencePack(evidence=evidence, citations=citations)

    def _max_cards_per_item(self, retrieval_artifact: dict[str, Any]) -> int:
        configured = max(1, int(self.settings.answer_max_cards_per_item))
        schema = retrieval_artifact.get("schema") or {}
        mode = str(schema.get("mode") or "")
        if mode in {"item_summary", "series_slice_summary"} or schema.get("limit_items") == 1:
            return max(configured, 12)
        return configured

    def _redact_request_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        redacted = {
            "model": payload.get("model"),
            "temperature": payload.get("temperature"),
            "messages": payload.get("messages"),
        }
        if "enable_thinking" in payload:
            redacted["enable_thinking"] = payload.get("enable_thinking")
        return redacted


def _resolve_codex_bin(value: str) -> str:
    candidate = value.strip() or "codex"
    path = Path(candidate).expanduser()
    if path.exists():
        return str(path)
    resolved = shutil.which(candidate)
    if resolved:
        return resolved
    raise RuntimeError(f"Codex executable not found: {candidate}")


def _codex_answer_prompt(payload: dict[str, Any]) -> str:
    messages = payload.get("messages") or []
    sections = [
        "你是个人投研知识库的回答后端。请严格根据下列 chat messages 生成最终回答。",
        "只输出最终 Markdown 答案，不要输出解释、代码块、调试信息或额外前后缀。",
    ]
    for index, message in enumerate(messages, start=1):
        role = str((message or {}).get("role") or "user")
        content = str((message or {}).get("content") or "")
        sections.append(f"\n## Message {index}: {role}\n\n{content}")
    return "\n".join(sections).strip() + "\n"


def _strip_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return stripped
