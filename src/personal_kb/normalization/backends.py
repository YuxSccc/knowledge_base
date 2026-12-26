from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from ..config import AppPaths, Settings
from ..storage import stable_id
from ..utils import utc_now_iso


@dataclass(frozen=True)
class StageExecutionResult:
    content: str
    raw_payload: dict[str, Any]
    usage_json: dict[str, Any]
    metadata_json: dict[str, Any]
    provider: str
    model_name: str


class ModelStageError(RuntimeError):
    def __init__(self, message: str, *, provider: str, model: str) -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model


@contextmanager
def model_stage(provider: str, model: str) -> Iterator[None]:
    """Keep the failing stage's identity through shared sync and worker error handling."""
    try:
        yield
    except Exception as exc:
        raise ModelStageError(str(exc), provider=provider, model=model) from exc


class StageRunner(Protocol):
    provider: str
    model_name: str

    def run_stage1(
        self,
        *,
        item_id: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
        output_path: Path,
    ) -> StageExecutionResult:
        ...

    def run_stage2(
        self,
        *,
        item_id: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
        output_path: Path,
    ) -> StageExecutionResult:
        ...


class OpenAICompatibleStageRunner:
    provider = "openai_compatible_chat"

    def __init__(
        self,
        *,
        settings: Settings,
        chat_completion: Callable[[str, str], dict[str, Any]],
        message_content: Callable[[dict[str, Any]], str],
    ) -> None:
        self.settings = settings
        self.model_name = settings.llm_model
        self._chat_completion = chat_completion
        self._message_content = message_content

    def run_stage1(
        self,
        *,
        item_id: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
        output_path: Path,
    ) -> StageExecutionResult:
        return self._run(prompt_text=prompt_text, prompt_meta=prompt_meta, stage="stage1_text")

    def run_stage2(
        self,
        *,
        item_id: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
        output_path: Path,
    ) -> StageExecutionResult:
        return self._run(prompt_text=prompt_text, prompt_meta=prompt_meta, stage="stage2_merge")

    def _run(self, *, prompt_text: str, prompt_meta: dict[str, Any], stage: str) -> StageExecutionResult:
        response_payload = self._chat_completion(prompt_text, self.model_name)
        content = self._message_content(response_payload)
        raw_payload = {
            "provider": self.provider,
            "model": self.model_name,
            "stage": stage,
            "response_payload": response_payload,
        }
        return StageExecutionResult(
            content=content,
            raw_payload=raw_payload,
            usage_json=response_payload.get("usage") or {},
            metadata_json=prompt_meta,
            provider=self.provider,
            model_name=self.model_name,
        )


class CodexSubagentStageRunner:
    provider = "codex_subagent"

    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.model_name = f"{self.provider}:{settings.codex_model}"

    def run_stage1(
        self,
        *,
        item_id: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
        output_path: Path,
    ) -> StageExecutionResult:
        return self._run(
            item_id=item_id,
            stage="stage1_text",
            marker="# Stage1 Chunk Note",
            prompt_text=prompt_text,
            prompt_meta=prompt_meta,
        )

    def run_stage2(
        self,
        *,
        item_id: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
        output_path: Path,
    ) -> StageExecutionResult:
        return self._run(
            item_id=item_id,
            stage="stage2_merge",
            marker="# Normalized Note",
            prompt_text=prompt_text,
            prompt_meta=prompt_meta,
        )

    def _run(
        self,
        *,
        item_id: str,
        stage: str,
        marker: str,
        prompt_text: str,
        prompt_meta: dict[str, Any],
    ) -> StageExecutionResult:
        codex_bin = _resolve_codex_bin(self.settings.codex_bin)
        run_id = stable_id("codex", f"{utc_now_iso()}:{item_id}:{stage}:{prompt_meta.get('prompt_sha256')}", length=24)
        # Codex checks every parent of -o and rejects symlinks such as a relocated data directory.
        run_dir = self.paths.tool_cache_dir.resolve() / "codex_normalize_runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        raw_output_path = run_dir / f"{item_id}_{stage}.md"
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
            str(raw_output_path),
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
            timeout=3600,
            check=False,
        )
        raw_text = raw_output_path.read_text(encoding="utf-8") if raw_output_path.exists() else completed.stdout
        accepted_nonzero_exit = False
        if completed.returncode != 0:
            try:
                _extract_marked_markdown(raw_text, marker=marker)
                accepted_nonzero_exit = True
            except Exception:
                failure_payload = {
                    "provider": self.provider,
                    "model": self.model_name,
                    "stage": stage,
                    "item_id": item_id,
                    "exit_code": completed.returncode,
                    "run_dir": str(run_dir),
                    "raw_output_path": str(raw_output_path),
                    "stdout_tail": completed.stdout[-4000:],
                    "stderr_tail": completed.stderr[-4000:],
                    "raw_output_tail": raw_text[-4000:],
                    "prompt_meta": prompt_meta,
                }
                (run_dir / "failure.json").write_text(json.dumps(failure_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                diagnostic = _codex_failure_diagnostic(completed.stdout, completed.stderr, raw_text)
                raise RuntimeError(
                    f"codex normalize {stage} failed exit={completed.returncode} run_dir={run_dir}: {diagnostic}"
                )
        content = _extract_marked_markdown(raw_text, marker=marker)
        prompt_tokens = _estimate_tokens(prompt_text)
        parsed_usage = parse_codex_token_usage(completed.stdout, completed.stderr, raw_text)
        metadata_json = {
            **prompt_meta,
            "provider": self.provider,
            "codex_bin": codex_bin,
            "codex_model": self.settings.codex_model,
            "codex_reasoning_effort": self.settings.codex_reasoning_effort,
            "raw_output_path": str(raw_output_path),
            "prompt_chars": len(prompt_text),
            "estimated_prompt_tokens": prompt_tokens,
            "usage_estimated": not bool(parsed_usage),
        }
        if accepted_nonzero_exit:
            metadata_json["accepted_nonzero_exit"] = completed.returncode
        raw_payload = {
            "provider": self.provider,
            "model": self.model_name,
            "stage": stage,
            "raw_output_path": str(raw_output_path),
            "metadata": metadata_json,
            "usage": parsed_usage,
            "stdout_tail": completed.stdout[-2000:],
            "stderr_tail": completed.stderr[-2000:],
        }
        return StageExecutionResult(
            content=content,
            raw_payload=raw_payload,
            usage_json=parsed_usage,
            metadata_json=metadata_json,
            provider=self.provider,
            model_name=self.model_name,
        )


def build_stage_runner(
    *,
    root: Path,
    paths: AppPaths,
    settings: Settings,
    chat_completion: Callable[[str, str], dict[str, Any]],
    message_content: Callable[[dict[str, Any]], str],
) -> StageRunner:
    if settings.normalize_backend == "openai_compatible":
        return OpenAICompatibleStageRunner(
            settings=settings,
            chat_completion=chat_completion,
            message_content=message_content,
        )
    if settings.normalize_backend == "codex_subagent":
        return CodexSubagentStageRunner(root=root, paths=paths, settings=settings)
    raise ValueError(f"Unsupported normalize backend: {settings.normalize_backend}")


def _resolve_codex_bin(value: str) -> str:
    candidate = value.strip() or "codex"
    path = Path(candidate).expanduser()
    if path.exists():
        return str(path)
    resolved = shutil.which(candidate)
    if resolved:
        return resolved
    raise RuntimeError(f"Codex executable not found: {candidate}")


def _extract_marked_markdown(raw_text: str, *, marker: str) -> str:
    index = raw_text.find(marker)
    if index < 0:
        raise ValueError(f"Codex output missing required marker: {marker}")
    return raw_text[index:].strip() + "\n"


def _codex_failure_diagnostic(stdout: str, stderr: str, raw_text: str) -> str:
    for text in (stderr, stdout, raw_text):
        cleaned = text.strip()
        if cleaned:
            return cleaned[-1200:]
    return "no stdout/stderr/raw output"


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def parse_codex_token_usage(*texts: str) -> dict[str, int]:
    """Parse Codex CLI's terminal token summary when present.

    The CLI currently reports a single total token count such as:

        tokens used
        42,007

    It does not provide a stable prompt/completion split, so we only persist
    total_tokens and leave in/out unset.
    """

    for text in texts:
        if not text:
            continue
        match = re.search(r"tokens\s+used\s*[\r\n]+([\d,]+)", text, flags=re.IGNORECASE)
        if not match:
            match = re.search(r"([\d,]+)\s+tokens\s+used", text, flags=re.IGNORECASE)
        if not match:
            continue
        try:
            total = int(match.group(1).replace(",", ""))
        except ValueError:
            continue
        if total > 0:
            return {"total_tokens": total}
    return {}


def stage_result_to_raw_payload(
    *,
    result: StageExecutionResult,
    generated_at: str,
    request_metadata: dict[str, Any],
    visual_state: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    payload = dict(result.raw_payload)
    payload["provider"] = result.provider
    payload["model"] = result.model_name
    payload["generated_at"] = generated_at
    payload["request_metadata"] = request_metadata
    if visual_state is not None:
        payload["visual_state"] = visual_state
    if error is not None:
        payload["error"] = error
    return payload


__all__ = [
    "CodexSubagentStageRunner",
    "OpenAICompatibleStageRunner",
    "StageExecutionResult",
    "StageRunner",
    "build_stage_runner",
    "parse_codex_token_usage",
    "stage_result_to_raw_payload",
]
