from __future__ import annotations

import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Iterable
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .app import KnowledgeBaseApp
from .auth import BilibiliAuthService, BilibiliQrSession, ZsxqAuthService
from .config import AppPaths, Settings
from .documents import SUPPORTED_DOCUMENT_SUFFIXES
from .local_video import SUPPORTED_LOCAL_VIDEO_SUFFIXES
from .item_status import item_health
from .server_jobs import AddJobManager
from .server_settings import SETTINGS_BY_KEY, SETTINGS_CATALOG, validate_setting_value
from .series import list_series_definitions
from .storage import item_paths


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


class SettingsUpdateRequest(BaseModel):
    # Validate individual values without including a submitted credential in error responses.
    changes: dict[str, Any]


class AskRequest(BaseModel):
    query: str
    limit: int | None = None


class NormalizeRequest(BaseModel):
    target: str | None = None
    batch: bool = False


class IndexRequest(BaseModel):
    target: str | None = None
    recreate: bool = False
    batch: bool = False
    collect_only: bool = False


def create_app(root: Path | None = None) -> FastAPI:
    resolved_root = (root or Path(__file__).resolve().parents[2]).resolve()
    kb = KnowledgeBaseApp(resolved_root)
    add_jobs = AddJobManager(kb)
    bilibili_qr_sessions: dict[str, BilibiliQrSession] = {}
    app = FastAPI(title="Personal Knowledge Base", version=__version__)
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
        return {"results": kb.normalize(request.target, use_batch=request.batch)}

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
        "local_video": "本地视频",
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
