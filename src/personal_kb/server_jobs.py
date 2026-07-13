from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TYPE_CHECKING

from .local_video import is_supported_local_video_path
from .tencent_meeting import is_tencent_meeting_curl_recipe

if TYPE_CHECKING:
    from .app import KnowledgeBaseApp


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
        normalize: bool,
        classify_series: bool,
        index: bool,
    ) -> dict[str, Any]:
        now = _now_iso()
        job = {
            "job_id": _new_job_id(),
            "status": "queued",
            "targets": targets,
            "metadata_by_target": metadata_by_target or {},
            "options": {
                "normalize": normalize,
                "classify_series": classify_series,
                "index": index,
            },
            "current_target_index": 0,
            "current_target": "",
            "steps": [],
            "results": [],
            "errors": [],
            "logs": [],
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
        }
        with self._lock:
            self._jobs[job["job_id"]] = job
        thread = threading.Thread(target=self._run, args=(job["job_id"],), daemon=True)
        thread.start()
        return self.get(job["job_id"]) or job

    def create_resume(
        self,
        *,
        item_ids: list[str],
        extract: bool,
        normalize: bool,
        classify_series: bool,
        index: bool,
    ) -> dict[str, Any]:
        now = _now_iso()
        job = {
            "job_id": _new_job_id(),
            "mode": "resume_item",
            "status": "queued",
            "targets": item_ids,
            "metadata_by_target": {},
            "options": {
                "extract": extract,
                "normalize": normalize,
                "classify_series": classify_series,
                "index": index,
            },
            "current_target_index": 0,
            "current_target": "",
            "steps": [],
            "results": [],
            "errors": [],
            "logs": [],
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
        }
        with self._lock:
            self._jobs[job["job_id"]] = job
        thread = threading.Thread(target=self._run, args=(job["job_id"],), daemon=True)
        thread.start()
        return self.get(job["job_id"]) or job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [_clone_jsonable(job) for job in self._jobs.values()]
        return sorted(jobs, key=lambda row: str(row.get("created_at") or ""), reverse=True)[:50]

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return _clone_jsonable(job) if job else None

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
            return _clone_jsonable(job)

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
            if self._is_canceled(job_id):
                return
            self._mark(job_id, status="pending", message="waiting for add pipeline lock")
            with self._execution_lock:
                if self._is_canceled(job_id):
                    return
                self._run_locked(job_id)
        finally:
            logging.getLogger().removeHandler(handler)

    def _run_locked(self, job_id: str) -> None:
        job = self.get(job_id)
        if not job:
            return
        if job.get("mode") == "resume_item":
            self._run_resume_locked(job_id, job)
            return
        targets = list(job.get("targets") or [])
        options = dict(job.get("options") or {})
        metadata_by_target = dict(job.get("metadata_by_target") or {})
        had_error = False
        self._mark(job_id, status="running", message="started")
        for target_index, target in enumerate(targets, start=1):
            if self._is_canceled(job_id):
                break
            self._update(job_id, current_target_index=target_index, current_target=target)
            target_result: dict[str, Any] = {"target": target, "steps": []}
            try:
                add_result = self._run_step(
                    job_id,
                    target_result,
                    "add",
                    lambda target=target: self._add_target(target, metadata_by_target.get(target) or {}),
                )
                item_ids = _item_ids_from_add_result(add_result)
                extract_targets = item_ids or [target]
                for extract_target in extract_targets:
                    self._run_step(job_id, target_result, "extract", lambda extract_target=extract_target: self.kb.extract(extract_target))
                if options.get("normalize", True):
                    for normalize_target in extract_targets:
                        self._run_step(job_id, target_result, "normalize", lambda normalize_target=normalize_target: self.kb.normalize(normalize_target))
                if options.get("classify_series", True):
                    for classify_target in extract_targets:
                        self._run_step(
                            job_id,
                            target_result,
                            "classify_series",
                            lambda classify_target=classify_target: self.kb.classify_series(classify_target),
                        )
                if options.get("index", True):
                    for index_target in extract_targets:
                        self._run_step(job_id, target_result, "index", lambda index_target=index_target: self.kb.index(index_target))
                target_result["status"] = "succeeded"
                target_result["add_results"] = add_result
            except Exception as exc:  # noqa: BLE001
                had_error = True
                target_result["status"] = "failed"
                target_result["error"] = str(exc)
                self._append_error(job_id, {"target": target, "error": str(exc)})
            self._append_result(job_id, target_result)
        status = "completed_with_errors" if had_error else "succeeded"
        if self._is_canceled(job_id):
            status = "canceled"
        self._mark(job_id, status=status, message="finished", finished=True)

    def _run_resume_locked(self, job_id: str, job: dict[str, Any]) -> None:
        targets = list(job.get("targets") or [])
        options = dict(job.get("options") or {})
        had_error = False
        self._mark(job_id, status="running", message="started")
        for target_index, item_id in enumerate(targets, start=1):
            if self._is_canceled(job_id):
                break
            self._update(job_id, current_target_index=target_index, current_target=item_id)
            target_result: dict[str, Any] = {"target": item_id, "item_id": item_id, "steps": []}
            try:
                item = self.kb.db.get_item(item_id)
                if not item:
                    raise ValueError(f"item not found: {item_id}")
                if str(item.get("status") or "") == "unavailable":
                    self._run_step(job_id, target_result, "retry_download", lambda item=item: self._retry_unavailable_item(item))
                if options.get("extract", True):
                    self._run_step(job_id, target_result, "extract", lambda item_id=item_id: self.kb.extract(item_id))
                if options.get("normalize", True):
                    self._run_step(job_id, target_result, "normalize", lambda item_id=item_id: self.kb.normalize(item_id))
                if options.get("classify_series", True):
                    self._run_step(job_id, target_result, "classify_series", lambda item_id=item_id: self.kb.classify_series(item_id))
                if options.get("index", True):
                    self._run_step(job_id, target_result, "index", lambda item_id=item_id: self.kb.index(item_id))
                target_result["status"] = "succeeded"
            except Exception as exc:  # noqa: BLE001
                had_error = True
                target_result["status"] = "failed"
                target_result["error"] = str(exc)
                self._append_error(job_id, {"target": item_id, "error": str(exc)})
            self._append_result(job_id, target_result)
        status = "completed_with_errors" if had_error else "succeeded"
        if self._is_canceled(job_id):
            status = "canceled"
        self._mark(job_id, status=status, message="finished", finished=True)

    def _run_step(self, job_id: str, target_result: dict[str, Any], name: str, func: Any) -> Any:
        step = {"name": name, "status": "running", "started_at": _now_iso(), "finished_at": None, "result": None, "error": None}
        self._append_step(job_id, step)
        target_result["steps"].append(step)
        try:
            result = func()
            step["status"] = "succeeded"
            step["result"] = result
            return result
        except Exception as exc:  # noqa: BLE001
            step["status"] = "failed"
            step["error"] = str(exc)
            raise
        finally:
            step["finished_at"] = _now_iso()
            self._replace_last_step(job_id, step)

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

    def _retry_unavailable_item(self, item: dict[str, Any]) -> Any:
        source_url = str(item.get("source_url") or "").strip()
        if not source_url:
            raise ValueError("item is unavailable and has no source_url to retry")
        self.kb.db.set_item_status(str(item["item_id"]), "pending", _now_iso())
        return self.kb.add(source_url)

    def _mark(self, job_id: str, *, status: str, message: str, finished: bool = False) -> None:
        payload: dict[str, Any] = {"status": status, "updated_at": _now_iso()}
        if finished:
            payload["finished_at"] = _now_iso()
        self._update(job_id, **payload)
        self.append_log(job_id, message)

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
            job = self._jobs.get(job_id)
            if not job:
                return
            job["steps"] = [*(job.get("steps") or []), step]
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


def _clone_jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _item_ids_from_add_result(add_result: Any) -> list[str]:
    item_ids: list[str] = []
    if not isinstance(add_result, list):
        return item_ids
    for row in add_result:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").strip()
        if status in {"ignored", "unavailable", "skipped_unavailable"}:
            continue
        item_id = str(row.get("item_id") or "").strip()
        if item_id and item_id not in item_ids:
            item_ids.append(item_id)
    return item_ids


def _has_local_file_metadata(metadata: dict[str, str]) -> bool:
    return any(
        str(metadata.get(key) or "").strip()
        for key in ("display_title", "title_mode", "author_name", "organization_name", "published_at_iso", "published_at_raw")
    )
