from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .app import KnowledgeBaseApp
from .auth import BilibiliAuthService, BilibiliQrSession, ZsxqAuthService
from .config import AppPaths
from .documents import SUPPORTED_DOCUMENT_SUFFIXES
from .item_status import item_health
from .series import list_series_definitions
from .storage import item_paths
from .tencent_meeting import is_tencent_meeting_curl_recipe


LOGGER = logging.getLogger(__name__)


class TargetRequest(BaseModel):
    target: str | None = None


class AddRequest(BaseModel):
    target: str


class AddPresetRequest(BaseModel):
    label: str
    target: str


class AddJobRequest(BaseModel):
    targets: list[str]
    metadata_by_target: dict[str, dict[str, str]] = {}
    normalize: bool = True
    classify_series: bool = True
    index: bool = True


class ResumeItemRequest(BaseModel):
    extract: bool = True
    normalize: bool = True
    classify_series: bool = True
    index: bool = True


class SeriesDefinitionRequest(BaseModel):
    series_id: str
    name: str
    query_description: str = ""
    classifier_description: str = ""
    organization_name: str | None = None
    creators: list[str] = []
    source_types: list[str] = []
    enabled: bool = True


class SettingRequest(BaseModel):
    key: str
    value: str
    is_secret: bool = False


class AskRequest(BaseModel):
    query: str
    limit: int | None = None


class NormalizeRequest(BaseModel):
    target: str | None = None
    batch: bool = False


class IndexRequest(BaseModel):
    target: str | None = None
    recreate: bool = False


def create_app(root: Path | None = None) -> FastAPI:
    resolved_root = (root or Path(__file__).resolve().parents[2]).resolve()
    kb = KnowledgeBaseApp(resolved_root)
    add_jobs = AddJobManager(kb)
    bilibili_qr_sessions: dict[str, BilibiliQrSession] = {}
    app = FastAPI(title="Personal Knowledge Base", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "root": str(resolved_root)}

    @app.get("/api/items")
    def list_items() -> dict[str, Any]:
        notes = {note["item_id"]: note for note in kb.db.list_normalized_notes()}
        index_statuses = {status["item_id"]: status for status in kb.db.list_item_index_statuses()}
        rows = [_item_summary(item, notes.get(item["item_id"]), index_statuses.get(item["item_id"])) for item in kb.db.list_items()]
        creators = sorted({row["creator"] for row in rows if row.get("creator")})
        source_types = sorted({row["source_type"] for row in rows if row.get("source_type")})
        return {"items": rows, "creators": creators, "source_types": source_types}

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str) -> dict[str, Any]:
        item = kb.db.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"item not found: {item_id}")
        note = kb.db.get_normalized_note(item_id)
        index_status = kb.db.get_item_index_status(item_id)
        paths = item_paths(AppPaths.from_root(resolved_root), item_id)
        return {
            "item": _item_summary(item, note, index_status),
            "raw_item": item,
            "assets": kb.db.get_assets(item_id),
            "normalized": note,
            "normalize_stage_runs": kb.db.list_normalize_stage_runs(item_id),
            "llm_usage_events": kb.db.list_llm_usage_events(scope_type="item", scope_id=item_id, limit=50),
            "model_note": _read_optional_text(paths.normalized_dir / "model_note.md"),
            "visual_enhanced_report": _read_optional_text(paths.normalized_dir / "visual_enhanced_report.md"),
            "visual_source_notes": _read_optional_text(paths.normalized_dir / "visual_source_notes.md")
            or _read_optional_text(paths.extracted_dir / "visual" / "vision_notes.md"),
            "visual_enhanced_cost": _read_optional_json(paths.normalized_dir / "visual_enhanced_cost.json")
            or _read_optional_json(paths.extracted_dir / "visual" / "visual_cost.json"),
            "structured_note_path": str(paths.normalized_dir / "structured_note.json"),
            "model_note_path": str(paths.normalized_dir / "model_note.md"),
            "visual_enhanced_report_path": str(paths.normalized_dir / "visual_enhanced_report.md"),
            "visual_enhanced_cost_path": str(paths.normalized_dir / "visual_enhanced_cost.json"),
            "extracted_files": _list_files(paths.extracted_dir),
            "raw_files": _list_files(paths.raw_dir),
        }

    @app.post("/api/items/{item_id}/resume")
    def resume_item(item_id: str, request: ResumeItemRequest) -> dict[str, Any]:
        if not kb.db.get_item(item_id):
            raise HTTPException(status_code=404, detail=f"item not found: {item_id}")
        return add_jobs.create_resume(
            item_ids=[item_id],
            extract=request.extract,
            normalize=request.normalize,
            classify_series=request.classify_series,
            index=request.index,
        )

    @app.get("/api/items/{item_id}/file")
    def get_item_file(item_id: str, rel_path: str) -> FileResponse:
        paths = item_paths(AppPaths.from_root(resolved_root), item_id)
        base = paths.item_dir.resolve()
        file_path = (base / rel_path).resolve()
        if base not in file_path.parents and file_path != base:
            raise HTTPException(status_code=400, detail="path escapes item directory")
        if not file_path.exists() or not file_path.is_file():
            raise HTTPException(status_code=404, detail="file not found")
        return FileResponse(file_path)

    @app.post("/api/add")
    def add(request: AddRequest) -> dict[str, Any]:
        return {"results": kb.add(request.target)}

    @app.post("/api/add-jobs")
    def create_add_job(request: AddJobRequest) -> dict[str, Any]:
        targets = [target.strip() for target in request.targets if target and target.strip()]
        if not targets:
            raise HTTPException(status_code=400, detail="at least one non-empty target is required")
        return add_jobs.create(
            targets=targets,
            metadata_by_target=request.metadata_by_target,
            normalize=request.normalize,
            classify_series=request.classify_series,
            index=request.index,
        )

    @app.post("/api/add-files")
    async def create_add_file_job(
        files: list[UploadFile] = File(...),
        metadata_json: str = Form(default="{}"),
        normalize: bool = Form(default=True),
        classify_series: bool = Form(default=True),
        index: bool = Form(default=True),
    ) -> dict[str, Any]:
        if not files:
            raise HTTPException(status_code=400, detail="at least one file is required")
        for upload in files:
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in SUPPORTED_DOCUMENT_SUFFIXES:
                raise HTTPException(
                    status_code=400,
                    detail=f"unsupported file type: {upload.filename or 'unnamed file'}",
                )
        upload_dir = kb.paths.tool_cache_dir / "web_uploads" / uuid4().hex
        upload_dir.mkdir(parents=True, exist_ok=True)
        targets: list[str] = []
        upload_metadata = _parse_upload_metadata(metadata_json)
        upload_time = _now_iso()
        metadata_by_target: dict[str, dict[str, str]] = {}
        try:
            for index_no, upload in enumerate(files):
                filename = _safe_upload_filename(upload.filename or f"upload_{index_no + 1}")
                destination = upload_dir / filename
                with destination.open("wb") as handle:
                    while chunk := await upload.read(1024 * 1024):
                        handle.write(chunk)
                targets.append(str(destination))
                metadata_by_target[str(destination)] = {
                    **upload_metadata,
                    "published_at_iso": upload_time,
                    "published_at_raw": f"web_upload:{upload_time}",
                }
        except Exception:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise
        return add_jobs.create(
            targets=targets,
            metadata_by_target=metadata_by_target,
            normalize=normalize,
            classify_series=classify_series,
            index=index,
        )

    @app.get("/api/add-jobs")
    def list_add_jobs() -> dict[str, Any]:
        return {"jobs": add_jobs.list()}

    @app.get("/api/add-jobs/{job_id}")
    def get_add_job(job_id: str) -> dict[str, Any]:
        job = add_jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"add job not found: {job_id}")
        return job

    @app.post("/api/add-jobs/{job_id}/cancel")
    def cancel_add_job(job_id: str) -> dict[str, Any]:
        job = add_jobs.cancel(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"add job not found: {job_id}")
        return job

    @app.get("/api/add-presets")
    def list_add_presets() -> dict[str, Any]:
        return {"presets": kb.db.list_add_presets()}

    @app.post("/api/add-presets")
    def create_add_preset(request: AddPresetRequest) -> dict[str, Any]:
        label = request.label.strip()
        target = request.target.strip()
        if not label or not target:
            raise HTTPException(status_code=400, detail="label and target are required")
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "preset_id": uuid4().hex,
            "label": label,
            "target": target,
            "created_at": now,
            "updated_at": now,
        }
        kb.db.insert_add_preset(row)
        return row

    @app.delete("/api/add-presets/{preset_id}")
    def delete_add_preset(preset_id: str) -> dict[str, Any]:
        return {"deleted": kb.db.delete_add_preset(preset_id)}

    @app.get("/api/auth/bilibili/status")
    def bilibili_auth_status(online: bool = True) -> dict[str, Any]:
        return BilibiliAuthService(kb.bilibili).status(online=online)

    @app.post("/api/auth/bilibili/qr-login")
    def start_bilibili_qr_login() -> dict[str, Any]:
        login_id = uuid4().hex
        session, payload = BilibiliAuthService(kb.bilibili).generate_qr_session(login_id=login_id)
        bilibili_qr_sessions[login_id] = session
        return payload

    @app.get("/api/auth/bilibili/qr-login/{login_id}")
    def poll_bilibili_qr_login(login_id: str) -> dict[str, Any]:
        session = bilibili_qr_sessions.get(login_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"bilibili login session not found: {login_id}")
        if datetime.now(timezone.utc).timestamp() > session.expires_at:
            bilibili_qr_sessions.pop(login_id, None)
            return {"status": "expired", "code": 86038}
        result = BilibiliAuthService(kb.bilibili).poll_qr_session(qrcode_key=session.qrcode_key)
        if result.get("status") in {"succeeded", "expired"}:
            bilibili_qr_sessions.pop(login_id, None)
        return result

    @app.delete("/api/auth/bilibili/qr-login/{login_id}")
    def cancel_bilibili_qr_login(login_id: str) -> dict[str, Any]:
        existed = login_id in bilibili_qr_sessions
        bilibili_qr_sessions.pop(login_id, None)
        return {"deleted": 1 if existed else 0}

    @app.get("/api/auth/zsxq/status")
    def zsxq_auth_status(group_id: str | None = None) -> dict[str, Any]:
        return ZsxqAuthService(kb.zsxq).status(group_id=group_id)

    @app.get("/api/series")
    def list_series() -> dict[str, Any]:
        definitions = [definition.to_dict() for definition in list_series_definitions(kb.db, include_disabled=True)]
        return {"series": definitions}

    @app.post("/api/series")
    def upsert_series(request: SeriesDefinitionRequest) -> dict[str, Any]:
        series_id = request.series_id.strip()
        name = request.name.strip()
        if not series_id or not name:
            raise HTTPException(status_code=400, detail="series_id and name are required")
        if not series_id.replace("_", "").replace("-", "").isalnum():
            raise HTTPException(status_code=400, detail="series_id must use letters, numbers, _ or -")
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "series_id": series_id,
            "name": name,
            "query_description": request.query_description.strip(),
            "classifier_description": request.classifier_description.strip(),
            "organization_name": (request.organization_name or "").strip() or None,
            "creators": _clean_string_list(request.creators),
            "source_types": _clean_string_list(request.source_types),
            "enabled": 1 if request.enabled else 0,
            "created_at": now,
            "updated_at": now,
        }
        kb.db.upsert_series_definition(row)
        return row

    @app.delete("/api/series/{series_id}")
    def delete_series(series_id: str) -> dict[str, Any]:
        return {"deleted": kb.db.delete_series_definition(series_id)}

    @app.post("/api/series/classify")
    def classify_all_series() -> dict[str, Any]:
        return {"results": kb.classify_series(None)}

    @app.get("/api/settings")
    def list_settings() -> dict[str, Any]:
        stored = {row["key"]: row for row in kb.db.list_app_settings()}
        settings = []
        for spec in SETTINGS_CATALOG:
            key = spec["key"]
            row = stored.get(key)
            value = str((row or {}).get("value") or "")
            if not value:
                value = os.environ.get(key, "")
            if not value and spec.get("settings_attr"):
                default_value = getattr(kb.settings, str(spec["settings_attr"]), "")
                value = "" if default_value is None else str(default_value)
            is_secret = bool(spec.get("is_secret") or (row or {}).get("is_secret"))
            settings.append(
                {
                    **spec,
                    "value": "" if is_secret else value,
                    "has_value": bool(value),
                    "masked_value": _mask_secret(value) if is_secret and value else "",
                    "source": "database" if row else ("environment" if key in os.environ else "default"),
                    "updated_at": (row or {}).get("updated_at"),
                }
            )
        return {"settings": settings}

    @app.post("/api/settings")
    def upsert_setting(request: SettingRequest) -> dict[str, Any]:
        key = request.key.strip()
        if key not in {row["key"] for row in SETTINGS_CATALOG}:
            raise HTTPException(status_code=400, detail=f"unsupported setting: {key}")
        value = request.value.strip()
        if not value:
            raise HTTPException(status_code=400, detail="setting value cannot be empty; delete it to use env/default")
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "key": key,
            "value": value,
            "is_secret": 1 if request.is_secret else 0,
            "updated_at": now,
        }
        kb.db.upsert_app_setting(row)
        kb.reload_settings()
        return {"key": key, "updated_at": now}

    @app.delete("/api/settings/{key}")
    def delete_setting(key: str) -> dict[str, Any]:
        deleted = kb.db.delete_app_setting(key)
        kb.reload_settings()
        return {"deleted": deleted}

    @app.post("/api/normalize")
    def normalize(request: NormalizeRequest) -> dict[str, Any]:
        return {"results": kb.normalize(request.target, use_batch=request.batch)}

    @app.post("/api/classify-series")
    def classify_series(request: TargetRequest) -> dict[str, Any]:
        return {"results": kb.classify_series(request.target)}

    @app.post("/api/index")
    def index(request: IndexRequest) -> dict[str, Any]:
        return {"results": kb.index(request.target, recreate=request.recreate)}

    @app.post("/api/retrieve")
    def retrieve(request: AskRequest) -> dict[str, Any]:
        return kb.retrieve(request.query, limit=request.limit)

    @app.post("/api/ask")
    def ask(request: AskRequest) -> dict[str, Any]:
        result = kb.ask(request.query, limit=request.limit)
        kb.db.insert_ask_history(
            {
                "history_id": uuid4().hex,
                "query": request.query,
                "limit_items": request.limit,
                "result_json": result,
                "answer_markdown": result.get("answer_markdown") or "",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return result

    @app.get("/api/ask-history")
    def list_ask_history(limit: int = 50) -> dict[str, Any]:
        return {"history": [_history_summary(row) for row in kb.db.list_ask_history(limit=limit)]}

    @app.delete("/api/ask-history/{history_id}")
    def delete_ask_history(history_id: str) -> dict[str, Any]:
        return {"deleted": kb.db.delete_ask_history(history_id)}

    @app.delete("/api/items/{item_id}/note")
    def delete_note(item_id: str) -> dict[str, Any]:
        return kb.delete_note(item_id)

    @app.delete("/api/items/{item_id}")
    def delete_item(item_id: str) -> dict[str, Any]:
        return kb.delete_item(item_id)

    static_dir = resolved_root / "web" / "dist"
    if static_dir.exists():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str) -> FileResponse:
            if path == "api" or path.startswith("api/"):
                raise HTTPException(status_code=404, detail=f"API route not found: /{path}")
            candidate = static_dir / path
            if path and candidate.exists() and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(static_dir / "index.html")
    else:
        LOGGER.warning("web/dist not found; API routes are available but the Web Console is not mounted")

    return app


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
    def __init__(self, kb: KnowledgeBaseApp) -> None:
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
            "job_id": uuid4().hex,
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
            "job_id": uuid4().hex,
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
                if options.get("normalize", True):
                    self._run_step(job_id, target_result, "normalize", lambda: self.kb.normalize(target))
                if options.get("classify_series", True):
                    self._run_step(job_id, target_result, "classify_series", lambda: self.kb.classify_series(target))
                if options.get("index", True):
                    self._run_step(job_id, target_result, "index", lambda: self.kb.index(target))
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
        if _has_local_document_metadata(metadata):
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


def _clone_jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _safe_upload_filename(filename: str) -> str:
    base = Path(filename).name.strip().replace("\x00", "")
    if not base:
        base = "upload"
    stem = Path(base).stem or "upload"
    suffix = Path(base).suffix.lower()
    safe_stem = re.sub(r"[^\w\u4e00-\u9fff .()（）【】\\-]+", "_", stem, flags=re.UNICODE).strip(" .")
    return f"{safe_stem or 'upload'}{suffix}"


def _parse_upload_metadata(value: str) -> dict[str, str]:
    try:
        payload = json.loads(value or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="invalid metadata_json") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="metadata_json must be an object")
    result: dict[str, str] = {}
    for key in ("display_title", "author_name", "organization_name", "title_mode"):
        text = str(payload.get(key) or "").strip()
        if text:
            result[key] = text
    return result


def _has_local_document_metadata(metadata: dict[str, str]) -> bool:
    return any(
        str(metadata.get(key) or "").strip()
        for key in ("display_title", "title_mode", "author_name", "organization_name", "published_at_iso", "published_at_raw")
    )


SETTINGS_CATALOG: list[dict[str, Any]] = [
    {"key": "KB_LLM_BASE_URL", "label": "LLM Base URL", "group": "LLM", "is_secret": False, "settings_attr": "llm_base_url"},
    {"key": "KB_LLM_API_KEY", "label": "LLM API Key", "group": "LLM", "is_secret": True, "settings_attr": "llm_api_key"},
    {"key": "KB_LLM_MODEL", "label": "LLM Model", "group": "LLM", "is_secret": False, "settings_attr": "llm_model"},
    {"key": "KB_LLM_TEMPERATURE", "label": "LLM Temperature", "group": "LLM", "is_secret": False, "settings_attr": "llm_temperature"},
    {"key": "KB_LLM_TIMEOUT_SECONDS", "label": "LLM Timeout Seconds", "group": "LLM", "is_secret": False, "settings_attr": "llm_timeout_seconds"},
    {"key": "KB_ANSWER_BACKEND", "label": "Answer Backend", "group": "Answer", "is_secret": False, "settings_attr": "answer_backend"},
    {"key": "KB_ANSWER_MODEL", "label": "Answer Model", "group": "Answer", "is_secret": False, "settings_attr": "answer_model"},
    {"key": "KB_ANSWER_TEMPERATURE", "label": "Answer Temperature", "group": "Answer", "is_secret": False, "settings_attr": "answer_temperature"},
    {"key": "KB_ANSWER_TIMEOUT_SECONDS", "label": "Answer Timeout Seconds", "group": "Answer", "is_secret": False, "settings_attr": "answer_timeout_seconds"},
    {"key": "KB_ANSWER_MAX_ITEMS", "label": "Answer Max Items", "group": "Answer", "is_secret": False, "settings_attr": "answer_max_items"},
    {
        "key": "KB_ANSWER_MAX_CARDS_PER_ITEM",
        "label": "Answer Max Cards Per Item",
        "group": "Answer",
        "is_secret": False,
        "settings_attr": "answer_max_cards_per_item",
    },
    {"key": "KB_NORMALIZE_BACKEND", "label": "Normalize Backend", "group": "Normalize", "is_secret": False, "settings_attr": "normalize_backend"},
    {"key": "KB_CODEX_BIN", "label": "Codex CLI", "group": "Normalize", "is_secret": False, "settings_attr": "codex_bin"},
    {"key": "KB_CODEX_MODEL", "label": "Codex Model", "group": "Normalize", "is_secret": False, "settings_attr": "codex_model"},
    {
        "key": "KB_CODEX_REASONING_EFFORT",
        "label": "Codex Reasoning Effort",
        "group": "Normalize",
        "is_secret": False,
        "settings_attr": "codex_reasoning_effort",
    },
    {"key": "KB_CODEX_WORKERS", "label": "Codex Workers", "group": "Normalize", "is_secret": False, "settings_attr": "codex_workers"},
    {"key": "KB_EMBEDDING_BASE_URL", "label": "Embedding Base URL", "group": "Embedding", "is_secret": False, "settings_attr": "embedding_base_url"},
    {"key": "KB_EMBEDDING_API_KEY", "label": "Embedding API Key", "group": "Embedding", "is_secret": True, "settings_attr": "embedding_api_key"},
    {"key": "KB_EMBEDDING_MODEL", "label": "Embedding Model", "group": "Embedding", "is_secret": False, "settings_attr": "embedding_model"},
    {"key": "KB_EMBEDDING_DIMENSION", "label": "Embedding Dimension", "group": "Embedding", "is_secret": False, "settings_attr": "embedding_dimension"},
    {"key": "KB_RERANK_API_KEY", "label": "Rerank API Key", "group": "Rerank", "is_secret": True, "settings_attr": "rerank_api_key"},
    {"key": "KB_RERANK_MODEL", "label": "Rerank Model", "group": "Rerank", "is_secret": False, "settings_attr": "rerank_model"},
    {"key": "KB_RERANK_TOP_N", "label": "Rerank Top N", "group": "Rerank", "is_secret": False, "settings_attr": "rerank_top_n"},
    {"key": "KB_ES_URL", "label": "Elasticsearch URL", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_url"},
    {"key": "KB_ES_INDEX", "label": "Elasticsearch Index", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_index"},
    {"key": "KB_ES_TEXT_ANALYZER", "label": "Elasticsearch Text Analyzer", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_text_analyzer"},
    {"key": "KB_ES_USERNAME", "label": "Elasticsearch Username", "group": "Elasticsearch", "is_secret": False, "settings_attr": "es_username"},
    {"key": "KB_ES_PASSWORD", "label": "Elasticsearch Password", "group": "Elasticsearch", "is_secret": True, "settings_attr": "es_password"},
    {"key": "KB_ZSXQ_ACCESS_TOKEN", "label": "知识星球 Access Token", "group": "Sources", "is_secret": True, "settings_attr": "zsxq_access_token"},
    {"key": "KB_ASR_MODEL", "label": "ASR Model", "group": "ASR", "is_secret": False, "settings_attr": "asr_model"},
    {"key": "KB_ASR_DEVICE", "label": "ASR Device", "group": "ASR", "is_secret": False, "settings_attr": "asr_device"},
    {"key": "KB_ASR_COMPUTE_TYPE", "label": "ASR Compute Type", "group": "ASR", "is_secret": False, "settings_attr": "asr_compute_type"},
    {"key": "KB_VISUAL_MAX_FRAMES_PER_HOUR", "label": "Visual Frames Per Hour", "group": "Visual", "is_secret": False, "settings_attr": "visual_max_frames_per_hour"},
    {"key": "KB_VISUAL_MAX_FRAMES_PER_MINUTE", "label": "Visual Frames Per Minute", "group": "Visual", "is_secret": False, "settings_attr": "visual_max_frames_per_minute"},
    {"key": "KB_VISUAL_FRAME_SELECTION_MODEL", "label": "Frame Selection Model", "group": "Visual", "is_secret": False, "settings_attr": "visual_frame_selection_model"},
    {"key": "KB_VISUAL_VISION_MODEL", "label": "Vision Model", "group": "Visual", "is_secret": False, "settings_attr": "visual_vision_model"},
]


def _mask_secret(value: str) -> str:
    if len(value) <= 8:
        return "••••••••"
    return f"••••••••••••••••••••{value[-4:]}"


def _clean_string_list(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _item_summary(
    item: dict[str, Any],
    note: dict[str, Any] | None,
    index_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    note_json = (note or {}).get("note_json") or {}
    health = item_health(item, note, index_status)
    title = _display_item_title(item, note_json)
    return {
        "item_id": item.get("item_id"),
        "title": title,
        "creator": item.get("creator_name") or note_json.get("inferred_creator") or "",
        "creator_inferred": bool(not item.get("creator_name") and note_json.get("inferred_creator")),
        "source_type": item.get("source_type") or "",
        "source_type_label": _source_type_label(str(item.get("source_type") or "")),
        "source_url": item.get("source_url") or "",
        "published_at": item.get("source_published_at") or "",
        "status": item.get("status") or "",
        "group_title": item.get("group_title") or "",
        "series": note_json.get("series") or [],
        "organizations": note_json.get("organizations") or [],
        "normalized_status": (note or {}).get("status") or "missing",
        "normalized_error": (note or {}).get("error_text") or "",
        "index_status": (index_status or {}).get("status") or "missing",
        "index_error": (index_status or {}).get("error_text") or "",
        "health_status": health["status"],
        "health_label": health["label"],
        "health_reason": health["reason"],
        "can_resume": health["can_resume"],
        "schema_version": note_json.get("schema_version"),
        "topic_card_count": len(note_json.get("topic_cards") or []),
        "source_shape": note_json.get("source_shape") or "",
        "coverage_density": note_json.get("coverage_density") or "",
        "doc_summary": note_json.get("doc_summary") or "",
        "primary_topics": note_json.get("primary_topics") or [],
    }


def _display_item_title(item: dict[str, Any], note_json: dict[str, Any]) -> str:
    source_native = item.get("source_native") or {}
    title_mode = source_native.get("title_mode") if isinstance(source_native, dict) else None
    if title_mode == "normalize":
        canonical_title = str(note_json.get("canonical_title") or "").strip()
        if canonical_title:
            return canonical_title
    return str(item.get("title") or "")


def _history_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "history_id": row.get("history_id"),
        "query": row.get("query") or "",
        "limit_items": row.get("limit_items"),
        "answer_markdown": row.get("answer_markdown") or "",
        "created_at": row.get("created_at") or "",
        "result": row.get("result_json") or {},
    }


def _source_type_label(source_type: str) -> str:
    return {
        "bilibili_video": "B站视频",
        "youtube_video": "YouTube 视频",
        "xiaohongshu_live_replay": "小红书回放",
        "tencent_meeting_recording": "腾讯会议",
        "zsxq_pdf_document": "知识星球 PDF",
        "zsxq_talk": "知识星球长文",
        "pdf_document": "PDF 文档",
        "markdown_document": "Markdown 文档",
        "text_document": "文本",
    }.get(source_type, source_type)


def _read_optional_text(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _read_optional_json(path: Path) -> Any:
    if not path.exists() or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"error": "invalid_json", "path": str(path)}


def _list_files(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    result: list[dict[str, Any]] = []
    for candidate in sorted(path.rglob("*")):
        if not candidate.is_file():
            continue
        result.append(
            {
                "name": candidate.name,
                "path": str(candidate),
                "rel_path": candidate.relative_to(path.parent).as_posix(),
                "size_bytes": candidate.stat().st_size,
            }
        )
    return result


app = create_app()
