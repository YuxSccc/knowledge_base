from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TYPE_CHECKING

from .ingest_common import ingest_cancellation
from .item_status import Stage, item_health
from .job_status import added_item_ids, enabled_stages, job_progress, resume_options, resume_start, step_outcome
from .local_video import is_supported_local_video_path
from .tencent_meeting import is_tencent_meeting_curl_recipe

if TYPE_CHECKING:
    from .app import KnowledgeBaseApp


class _JobCanceled(Exception):
    """Stop at the next step boundary while keeping completed step results."""


class AddJobLogHandler(logging.Handler):
    def __init__(self, manager: "AddJobManager", job_id: str, thread_id: int) -> None:
        super().__init__(level=logging.INFO)
        self.manager = manager
        self.job_id = job_id
        self.thread_id = thread_id
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(filename)s:%(lineno)d %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self.thread_id:
            return
        try:
            self.manager.append_log(self.job_id, self.format(record))
        except Exception:  # noqa: BLE001
            return


class AddJobManager:
    def __init__(self, kb: "KnowledgeBaseApp") -> None:
        self.kb = kb
        self._lock = threading.RLock()
        self._execution_lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def create(
        self,
        *,
        targets: list[str],
        metadata_by_target: dict[str, dict[str, str]] | None,
        normalize_mode: str | None = None,
        normalize: bool,
        classify_series: bool,
        index: bool,
    ) -> dict[str, Any]:
        return self._enqueue(
            targets, {"normalize": normalize, "classify_series": classify_series, "index": index},
            metadata_by_target=metadata_by_target or {}, normalize_mode=normalize_mode,
        )

    def create_resume(
        self,
        *,
        item_ids: list[str],
        extract: bool,
        normalize: bool,
        classify_series: bool,
        index: bool,
    ) -> dict[str, Any]:
        """Explicit stage switches for existing API clients."""
        options = {"extract": extract, "normalize": normalize, "classify_series": classify_series, "index": index}
        return self._enqueue(item_ids, options, mode="resume_item")

    def resume_item(self, item_id: str, *, retry_job_id: str | None = None) -> dict[str, Any]:
        """Plan a Library resume or retry one failed item with its original job's switches."""
        allowed: dict[str, bool] = {}
        failed_stage = None
        if retry_job_id is not None:
            source = self.get(retry_job_id)
            if source is None:
                raise LookupError("Original job not found. Resume from Library instead.")
            failure = next((row for row in source["progress"]["items"] if row["resume_id"] == item_id), None)
            if not failure:
                raise ValueError("No matching failed item to retry in this job")
            failed_stage = failure["stage"]
            allowed = source.get("allowed_stages", source["options"])

        item = self.kb.db.get_item(item_id)
        if not item:
            raise LookupError(f"item not found: {item_id}")
        start = self._resume_start(item, failed_stage)
        if start is None:
            raise ValueError("Item is already complete. Refresh Library.")
        options = resume_options(start, allowed)
        if not any(options.values()):
            raise ValueError("All remaining stages are disabled for this job")
        return self._enqueue(
            [item_id], options, mode="resume_item", auto_resume=True, resume_from=start,
            allowed_stages=allowed, retry_job_id=retry_job_id, failed_stage=failed_stage,
        )

    def _resume_start(self, item: dict[str, Any], failed_stage: str | None) -> Stage | None:
        item_id = item["item_id"]
        note = self.kb.db.get_normalized_note(item_id)
        index = self.kb.db.get_item_index_status(item_id)
        return resume_start(item_health(item, note, index), failed_stage)

    def _enqueue(self, targets: list[str], options: dict[str, bool], **fields: Any) -> dict[str, Any]:
        now = _now_iso()
        job = {
            "job_id": _new_job_id(),
            "status": "queued",
            "targets": targets,
            "options": options,
            "current_target_index": 0,
            "current_target": "",
            "steps": [],
            "results": [],
            "errors": [],
            "logs": [],
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
            **fields,
        }
        with self._lock:
            if job.get("auto_resume"):
                for active in self._jobs.values():
                    if (
                        active.get("auto_resume") and active["targets"] == targets
                        and active["status"] in {"queued", "pending", "running"}
                        and not active.get("cancel_requested")
                    ):
                        if active["retry_job_id"] != job["retry_job_id"]:
                            raise ValueError("Another resume is already in progress for this item")
                        return _snapshot(active)
            self._jobs[job["job_id"]] = job
        thread = threading.Thread(target=self._run, args=(job["job_id"],), daemon=True)
        thread.start()
        return self.get(job["job_id"]) or job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda row: row["created_at"], reverse=True)[:50]
            return [_snapshot(job) for job in jobs]

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return _snapshot(job) if job else None

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            if job.get("status") in {"queued", "pending"}:
                job["status"] = "canceled"
                job["cancel_requested"] = True
                job["finished_at"] = _now_iso()
                job["updated_at"] = _now_iso()
                logs = list(job.get("logs") or [])
                logs.append("canceled before execution")
                job["logs"] = logs[-300:]
            elif job.get("status") == "running":
                job["cancel_requested"] = True
                job["updated_at"] = _now_iso()
                logs = list(job.get("logs") or [])
                logs.append("cancel requested; running step will not be interrupted")
                job["logs"] = logs[-300:]
            return _snapshot(job)

    def append_log(self, job_id: str, line: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            logs = list(job.get("logs") or [])
            logs.append(line)
            job["logs"] = logs[-300:]
            job["updated_at"] = _now_iso()

    def _run(self, job_id: str) -> None:
        thread_id = threading.get_ident()
        handler = AddJobLogHandler(self, job_id, thread_id)
        logging.getLogger().addHandler(handler)
        try:
            if not self._mark(job_id, status="pending", message="waiting for add pipeline lock"):
                return
            with self._execution_lock:
                self._run_locked(job_id)
        finally:
            logging.getLogger().removeHandler(handler)

    def _run_locked(self, job_id: str) -> None:
        job = self.get(job_id)
        if not job:
            return
        resume = job.get("mode") == "resume_item"
        options = job["options"]
        had_error = False
        if not self._mark(job_id, status="running", message="started"):
            return
        for target_index, target in enumerate(job["targets"], start=1):
            if self._is_canceled(job_id):
                break
            self._update(job_id, current_target_index=target_index, current_target=target)
            target_result: dict[str, Any] = {"target": target, "status": "succeeded", "steps": []}
            try:
                if resume:
                    target_result["item_id"] = target
                    item = self.kb.extractor.item_for_resume(target) if job.get("auto_resume") else self.kb.db.get_item(target)
                    if not item:
                        raise ValueError(f"item not found: {target}")
                    if job.get("auto_resume"):
                        options = self._recheck_resume(job, item)
                    if not any(options.values()):
                        reason = "no_enabled_stages" if options else "already_complete"
                        target_result.update(status="skipped", reason=reason)
                        self._append_result(job_id, target_result)
                        continue
                    item_ids = self._prepare_resume(job_id, target_result, item, extract=options["extract"])
                else:
                    metadata = job["metadata_by_target"].get(target) or {}
                    with ingest_cancellation(lambda: self._is_canceled(job_id)):
                        added = self._run_step(job_id, target_result, "add", lambda: self._add_target(target, metadata))
                    target_result["add_results"] = added["result"]
                    if job.get("normalize_mode"):
                        # Unavailable videos also need the selection when resumed later.
                        all_ids = [row["item_id"] for row in added["result"] or [] if row.get("item_id")]
                        self.kb.db.set_normalize_mode(all_ids, job["normalize_mode"])
                    if self._is_canceled(job_id):
                        raise _JobCanceled
                    item_ids = added_item_ids(added["result"])

                # Each stage receives only items whose previous stage completed.
                for name in enabled_stages(options):
                    ready = []
                    for item_id in item_ids:
                        action = getattr(self.kb, name)
                        step = self._run_step(job_id, target_result, name, lambda: action(item_id), item_id=item_id)
                        if step["status"] == "succeeded":
                            ready.append(item_id)
                    item_ids = ready
            except _JobCanceled:
                if target_result["status"] != "failed":
                    target_result["status"] = "canceled"
            except Exception as exc:  # noqa: BLE001
                target_result.update(status="failed", error=str(exc))
                self._append_error(job_id, {"target": target, "error": str(exc)})
            had_error = had_error or target_result["status"] == "failed"
            self._append_result(job_id, target_result)
        status = "completed_with_errors" if had_error else "succeeded"
        self._mark(job_id, status=status, message="finished", finished=True)

    def _recheck_resume(self, job: dict[str, Any], item: dict[str, Any]) -> dict[str, bool]:
        """Re-evaluate after waiting in the queue. Only this selected item may incur disk I/O."""
        start = self._resume_start(item, job["failed_stage"])
        allowed = job["allowed_stages"]
        if start == "normalize" and allowed.get("extract", True) and not self.kb.has_normalize_input(item):
            start = "extract"
        options = resume_options(start, allowed) if start else {}
        self._update(job["job_id"], resume_from=start, options=options)
        return options

    def _prepare_resume(
        self, job_id: str, target_result: dict[str, Any], item: dict[str, Any], *, extract: bool
    ) -> list[str]:
        item_id = item["item_id"]
        if not extract:
            return [item_id]
        source = {
            "bilibili_video": self.kb.bilibili,
            "youtube_video": self.kb.youtube,
            "xiaohongshu_live_replay": self.kb.xiaohongshu,
        }.get(item.get("source_type"))
        if source is None or any(self.kb.extractor.raw_media_paths(item)):
            return [item_id]

        def retry_download() -> list[dict[str, Any]]:
            if not str(item.get("source_url") or "").strip():
                raise ValueError("Missing source URL. Add the original video link again.")
            source.retry_download(item)
            return [{"item_id": item_id, "status": "downloaded"}]

        step = self._run_step(job_id, target_result, "retry_download", retry_download, item_id=item_id)
        return [item_id] if step["status"] == "succeeded" else []

    def _run_step(
        self, job_id: str, target_result: dict[str, Any], name: str, func: Any, *, item_id: str | None = None
    ) -> dict[str, Any]:
        step = {"name": name, "status": "running", "started_at": _now_iso(), "finished_at": None, "result": None, "error": None}
        if item_id:
            step["item_id"] = item_id
        self._append_step(job_id, step)
        target_result["steps"].append(step)
        try:
            step["result"] = func()
            step["status"], step["error"] = step_outcome(name, step["result"], item_id)
        except Exception as exc:  # noqa: BLE001
            step["error"] = str(exc) or type(exc).__name__
        if step["error"]:
            step["status"] = "failed"
            target_result.update(status="failed", error=step["error"])
            self._append_error(job_id, {"target": item_id or target_result["target"], "step": name, "error": step["error"]})
        step["finished_at"] = _now_iso()
        self._replace_last_step(job_id, step)
        return step

    def _add_target(self, target: str, metadata: dict[str, str]) -> Any:
        if is_tencent_meeting_curl_recipe(target):
            return self.kb.add_tencent_meeting(
                target,
                display_title=metadata.get("display_title"),
                organization_name=metadata.get("organization_name"),
                author_name=metadata.get("author_name"),
            )
        if _has_local_file_metadata(metadata):
            local_path = Path(target).expanduser()
            if is_supported_local_video_path(local_path):
                return self.kb.add_local_video(
                    target,
                    display_title=metadata.get("display_title"),
                    title_mode=metadata.get("title_mode"),
                    organization_name=metadata.get("organization_name"),
                    author_name=metadata.get("author_name"),
                    published_at_iso=metadata.get("published_at_iso"),
                    published_at_raw=metadata.get("published_at_raw"),
                )
            return self.kb.add_local_document(
                target,
                display_title=metadata.get("display_title"),
                title_mode=metadata.get("title_mode"),
                organization_name=metadata.get("organization_name"),
                author_name=metadata.get("author_name"),
                published_at_iso=metadata.get("published_at_iso"),
                published_at_raw=metadata.get("published_at_raw"),
            )
        return self.kb.add(target)

    def _mark(self, job_id: str, *, status: str, message: str, finished: bool = False) -> bool:
        with self._lock:
            job = self._jobs[job_id]
            if job.get("cancel_requested"):
                if not finished:
                    return False
                status = "canceled"
            job["status"] = status
            if finished:
                job["finished_at"] = _now_iso()
            self.append_log(job_id, message)
            return True

    def _update(self, job_id: str, **updates: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.update(updates)
            job["updated_at"] = _now_iso()

    def _is_canceled(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            return bool(job and job.get("cancel_requested"))

    def _append_step(self, job_id: str, step: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs[job_id]
            # Register the running step atomically with respect to cancel().
            if job.get("cancel_requested"):
                raise _JobCanceled
            job["steps"].append(step.copy())
            job["updated_at"] = _now_iso()

    def _replace_last_step(self, job_id: str, step: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            steps = list(job.get("steps") or [])
            if steps:
                steps[-1] = step
            job["steps"] = steps
            job["updated_at"] = _now_iso()

    def _append_result(self, job_id: str, result: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["results"] = [*(job.get("results") or []), result]
            job["updated_at"] = _now_iso()

    def _append_error(self, job_id: str, error: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["errors"] = [*(job.get("errors") or []), error]
            job["updated_at"] = _now_iso()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_job_id() -> str:
    from uuid import uuid4

    return uuid4().hex


def _snapshot(job: dict[str, Any]) -> dict[str, Any]:
    snapshot = json.loads(json.dumps(job, ensure_ascii=False, default=str))
    snapshot["progress"] = job_progress(snapshot)
    return snapshot


def _has_local_file_metadata(metadata: dict[str, str]) -> bool:
    return any(
        str(metadata.get(key) or "").strip()
        for key in ("display_title", "title_mode", "author_name", "organization_name", "published_at_iso", "published_at_raw")
    )
