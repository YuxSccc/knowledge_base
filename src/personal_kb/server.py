from __future__ import annotations

import json
import logging
import os
import re
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from threading import Lock
from typing import Any, Iterable, Literal
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .app import KnowledgeBaseApp
from .auth import BilibiliAuthService, BilibiliQrSession, ZsxqAuthService
from .config import NORMALIZE_MODES, AppPaths, NormalizeMode, Settings
from .documents import SUPPORTED_DOCUMENT_SUFFIXES
from .fulltext import register_fulltext_routes
from .local_video import SUPPORTED_LOCAL_VIDEO_SUFFIXES
from .library import Library, item_summary
from .server_jobs import AddJobManager
from .server_settings import SETTINGS_BY_KEY, SETTINGS_CATALOG, validate_setting_value
from .series import list_series_definitions
from .storage import item_paths
from .subscriptions import register_subscription_routes, subscription_worker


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
    normalize_mode: NormalizeMode | None = None
    normalize: bool = True
    classify_series: bool = True
    index: bool = True


class AutomaticResumeRequest(BaseModel, extra="forbid"):
    retry_job_id: str | None = Field(default=None, min_length=1)


class ResumeItemRequest(BaseModel, extra="forbid"):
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


class SettingsUpdateRequest(BaseModel):
    # Validate individual values without including a submitted credential in error responses.
    changes: dict[str, Any]


class AskRequest(BaseModel):
    query: str
    limit: int | None = None


class NormalizeRequest(BaseModel):
    target: str | None = None
    batch: bool = False
    normalize_mode: NormalizeMode | None = None


class IndexRequest(BaseModel):
    target: str | None = None
    recreate: bool = False
    batch: bool = False
    collect_only: bool = False


def create_app(root: Path | None = None) -> FastAPI:
    resolved_root = (root or Path(__file__).resolve().parents[2]).resolve()
    kb = KnowledgeBaseApp(resolved_root)
    library = Library(kb.db)
    add_jobs = AddJobManager(kb)
    bilibili_qr_sessions: dict[str, BilibiliQrSession] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with subscription_worker(kb):
            yield

    app = FastAPI(title="Personal Knowledge Base", version=__version__, lifespan=lifespan)
    register_subscription_routes(app, kb)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_fulltext_routes(app, kb)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "root": str(resolved_root)}

    @app.get("/api/items")
    def list_items(
        page: int | None = Query(None, ge=1),
        page_size: int = Query(50, ge=1, le=200),
        q: str = "",
        source: str = "",
        creator: str = "",
        health: Literal["all", "ok", "warn", "error"] = "all",
    ) -> dict[str, Any]:
        return library.list_items(page=page, page_size=page_size, q=q, source=source, creator=creator, health=health)

    def require_item(item_id: str) -> dict[str, Any]:
        item = kb.db.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"item not found: {item_id}")
        return item

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str) -> dict[str, Any]:
        item = require_item(item_id)
        note = kb.db.get_normalized_note(item_id)
        index_status = kb.db.get_item_index_status(item_id)
        paths = item_paths(AppPaths.from_root(resolved_root), item_id)
        return {
            "item": item_summary(item, note, index_status),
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
    def resume_item(
        item_id: str, request: AutomaticResumeRequest | ResumeItemRequest | None = None
    ) -> dict[str, Any]:
        if not isinstance(request, ResumeItemRequest):
            try:
                return add_jobs.resume_item(item_id, retry_job_id=request.retry_job_id if request else None)
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        require_item(item_id)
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
            normalize_mode=request.normalize_mode,
            normalize=request.normalize,
            classify_series=request.classify_series,
            index=request.index,
        )

    @app.post("/api/add-files")
    async def create_add_file_job(
        files: list[UploadFile] = File(...),
        metadata_json: str = Form(default="{}"),
        normalize_mode: NormalizeMode | None = Form(default=None),
        normalize: bool = Form(default=True),
        classify_series: bool = Form(default=True),
        index: bool = Form(default=True),
    ) -> dict[str, Any]:
        if not files:
            raise HTTPException(status_code=400, detail="at least one file is required")
        for upload in files:
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in SUPPORTED_DOCUMENT_SUFFIXES | SUPPORTED_LOCAL_VIDEO_SUFFIXES:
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
                destination = upload_dir / str(index_no + 1) / filename
                destination.parent.mkdir()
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
            normalize_mode=normalize_mode,
            normalize=normalize,
            classify_series=classify_series,
            index=index,
        )

    @app.get("/api/add-jobs")
    def list_add_jobs() -> dict[str, Any]:
        return {"jobs": add_jobs.list(), "normalize_modes": NORMALIZE_MODES}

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

    def series_row(request: SeriesDefinitionRequest) -> dict[str, Any]:
        series_id = request.series_id.strip()
        name = request.name.strip()
        if not series_id or not name:
            raise HTTPException(status_code=400, detail="series_id and name are required")
        if not series_id.replace("_", "").replace("-", "").isalnum():
            raise HTTPException(status_code=400, detail="series_id must use letters, numbers, _ or -")
        return {
            "series_id": series_id,
            "name": name,
            "query_description": request.query_description.strip(),
            "classifier_description": request.classifier_description.strip(),
            "organization_name": (request.organization_name or "").strip() or None,
            "creators": _clean_string_list(request.creators),
            "source_types": _clean_string_list(request.source_types),
            "enabled": 1 if request.enabled else 0,
            "updated_at": _now_iso(),
        }

    @app.post("/api/series")
    def create_series(request: SeriesDefinitionRequest) -> dict[str, Any]:
        row = series_row(request)
        row["created_at"] = row["updated_at"]
        if not kb.db.insert_series_definition(row):
            raise HTTPException(status_code=409, detail=f"Series ID {row['series_id']} already exists")
        return row

    @app.put("/api/series/{series_id}")
    def update_series(series_id: str, request: SeriesDefinitionRequest) -> dict[str, Any]:
        row = series_row(request)
        if series_id != row["series_id"]:
            raise HTTPException(status_code=400, detail="Series ID cannot be changed")
        if not kb.db.update_series_definition(row):
            raise HTTPException(status_code=404, detail=f"Series not found: {series_id}")
        return row

    @app.delete("/api/series/{series_id}")
    def delete_series(series_id: str) -> dict[str, Any]:
        return {"deleted": kb.db.delete_series_definition(series_id)}

    @app.post("/api/series/classify")
    def classify_all_series() -> dict[str, Any]:
        return {"results": kb.classify_series(None)}

    settings_lock = Lock()

    @app.get("/api/settings")
    def list_settings() -> dict[str, Any]:
        with settings_lock:
            stored = {row["key"]: row for row in kb.db.list_app_settings()}
            current_settings = kb.settings
        settings = []
        for spec in SETTINGS_CATALOG:
            key = spec["key"]
            row = stored.get(key)
            env_value = os.environ.get(key, "")
            value = str((row or {}).get("value") or "") or env_value
            if not value and spec.get("settings_attr"):
                default_value = getattr(current_settings, str(spec["settings_attr"]), "")
                value = "" if default_value is None else str(default_value)
            is_secret = bool(spec.get("is_secret") or (row or {}).get("is_secret"))
            source = "database" if row else ("environment" if key in os.environ else "default")
            settings.append(
                {
                    **spec,
                    "is_secret": is_secret,
                    "value": "" if is_secret else value,
                    "has_value": bool(value),
                    "masked_value": _mask_secret(value) if is_secret and value else "",
                    "source": source,
                    "updated_at": (row or {}).get("updated_at"),
                }
            )
        return {
            "settings": settings,
            "query_parser_model_override": os.environ.get("KB_QUERY_PARSER_MODEL", "").strip(),
        }

    def apply_settings_changes(
        changes: dict[str, Any],
        *,
        legacy_secret: bool = False,
        allow_unknown_reset: bool = False,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        upserts = []
        resets = []
        for key, value in changes.items():
            spec = SETTINGS_BY_KEY.get(key)
            if spec is None and not (allow_unknown_reset and value is None):
                raise HTTPException(status_code=400, detail=f"unsupported setting: {key}")
            if value is None:
                resets.append(key)
                continue
            if not isinstance(value, str):
                raise HTTPException(status_code=400, detail=f"{key} must be a string or null")
            value = value.strip()
            if not value:
                raise HTTPException(status_code=400, detail=f"{key} cannot be empty; reset it to use env/default")
            try:
                validate_setting_value(key, value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            upserts.append({
                "key": key,
                "value": value,
                "is_secret": int(legacy_secret or SETTINGS_BY_KEY[key]["is_secret"]),
                "updated_at": now,
            })

        def validate_candidate(rows: Iterable[dict[str, Any]]) -> Settings:
            try:
                candidate = kb.settings_from_overrides(rows)
            except ValueError:
                keys = ", ".join(changes)
                raise HTTPException(status_code=400, detail=f"{keys}: the resulting configuration is invalid") from None
            try:
                for key in resets:
                    if spec := SETTINGS_BY_KEY.get(key):
                        validate_setting_value(key, str(getattr(candidate, spec["settings_attr"])))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return candidate

        deleted = 0
        if changes:
            with settings_lock:
                candidate, deleted = kb.db.apply_app_settings(upserts, resets, validate_candidate)
                kb.reload_settings(candidate)
        return {"updated": len(upserts), "deleted": deleted, "updated_at": now}

    @app.put("/api/settings")
    def update_settings(request: SettingsUpdateRequest) -> dict[str, Any]:
        return apply_settings_changes(request.changes)

    @app.post("/api/settings")
    def upsert_setting(request: SettingRequest) -> dict[str, Any]:
        key = request.key.strip()
        result = apply_settings_changes({key: request.value}, legacy_secret=request.is_secret)
        return {"key": key, "updated_at": result["updated_at"]}

    @app.delete("/api/settings/{key}")
    def delete_setting(key: str) -> dict[str, Any]:
        result = apply_settings_changes({key: None}, allow_unknown_reset=True)
        return {"deleted": result["deleted"]}

    @app.post("/api/normalize")
    def normalize(request: NormalizeRequest) -> dict[str, Any]:
        return {"results": kb.normalize(request.target, use_batch=request.batch, normalize_mode=request.normalize_mode)}

    @app.post("/api/classify-series")
    def classify_series(request: TargetRequest) -> dict[str, Any]:
        return {"results": kb.classify_series(request.target)}

    @app.post("/api/index")
    def index(request: IndexRequest) -> dict[str, Any]:
        return {
            "results": kb.index(
                request.target,
                recreate=request.recreate,
                use_batch=request.batch,
                collect_only=request.collect_only,
            )
        }

    @app.post("/api/retrieve")
    def retrieve(request: AskRequest) -> dict[str, Any]:
        return kb.retrieve(request.query, limit=request.limit)

    @app.post("/api/ask")
    def ask(request: AskRequest) -> dict[str, Any]:
        result = kb.ask(request.query, limit=request.limit)
        return kb.db.insert_ask_history(
            {
                "history_id": uuid4().hex,
                "query": request.query,
                "limit_items": request.limit,
                "result_json": result,
                "answer_markdown": result.get("answer_markdown") or "",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    @app.get("/api/ask-history")
    def list_ask_history(limit: int = 50) -> dict[str, Any]:
        return {"history": [_history_summary(row) for row in kb.db.list_ask_history(limit=limit)]}

    @app.delete("/api/ask-history/{history_id}")
    def delete_ask_history(history_id: str) -> dict[str, Any]:
        return {"deleted": kb.db.delete_ask_history(history_id)}

    @app.delete("/api/items/{item_id}/note")
    def delete_note(item_id: str) -> dict[str, Any]:
        return kb.delete_resolved_notes([require_item(item_id)])

    @app.delete("/api/items/{item_id}")
    def delete_item(item_id: str) -> dict[str, Any]:
        result = kb.delete_resolved_items([require_item(item_id)])
        if result["errors"]:
            reason = result["errors"][0]["error"]
            raise HTTPException(500, f"删除 {item_id} 未完成，已保留资料记录。请检查文件权限后重试。{reason}")
        return result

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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _history_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "history_id": row.get("history_id"),
        "query": row.get("query") or "",
        "limit_items": row.get("limit_items"),
        "answer_markdown": row.get("answer_markdown") or "",
        "created_at": row.get("created_at") or "",
        "result": row.get("result_json") or {},
    }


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


@cache
def __getattr__(name: str) -> FastAPI:
    """Keep the ASGI server:app entry point lazy so importing the factory never opens the live DB."""
    if name == "app":
        return create_app()
    raise AttributeError(name)
