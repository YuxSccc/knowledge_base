from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .app import KnowledgeBaseApp
from .config import AppPaths
from .storage import item_paths


class TargetRequest(BaseModel):
    target: str | None = None


class AddRequest(BaseModel):
    target: str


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
        rows = [_item_summary(item, notes.get(item["item_id"])) for item in kb.db.list_items()]
        creators = sorted({row["creator"] for row in rows if row.get("creator")})
        source_types = sorted({row["source_type"] for row in rows if row.get("source_type")})
        return {"items": rows, "creators": creators, "source_types": source_types}

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str) -> dict[str, Any]:
        item = kb.db.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"item not found: {item_id}")
        note = kb.db.get_normalized_note(item_id)
        paths = item_paths(AppPaths.from_root(resolved_root), item_id)
        return {
            "item": _item_summary(item, note),
            "raw_item": item,
            "assets": kb.db.get_assets(item_id),
            "normalized": note,
            "model_note": _read_optional_text(paths.normalized_dir / "model_note.md"),
            "structured_note_path": str(paths.normalized_dir / "structured_note.json"),
            "model_note_path": str(paths.normalized_dir / "model_note.md"),
            "extracted_files": _list_files(paths.extracted_dir),
            "raw_files": _list_files(paths.raw_dir),
        }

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
            candidate = static_dir / path
            if path and candidate.exists() and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(static_dir / "index.html")

    return app


def _item_summary(item: dict[str, Any], note: dict[str, Any] | None) -> dict[str, Any]:
    note_json = (note or {}).get("note_json") or {}
    return {
        "item_id": item.get("item_id"),
        "title": item.get("title") or "",
        "creator": item.get("creator_name") or "",
        "source_type": item.get("source_type") or "",
        "source_type_label": _source_type_label(str(item.get("source_type") or "")),
        "source_url": item.get("source_url") or "",
        "published_at": item.get("source_published_at") or "",
        "status": item.get("status") or "",
        "group_title": item.get("group_title") or "",
        "series": note_json.get("series") or [],
        "organizations": note_json.get("organizations") or [],
        "normalized_status": (note or {}).get("status") or "missing",
        "schema_version": note_json.get("schema_version"),
        "topic_card_count": len(note_json.get("topic_cards") or []),
        "source_shape": note_json.get("source_shape") or "",
        "coverage_density": note_json.get("coverage_density") or "",
        "doc_summary": note_json.get("doc_summary") or "",
        "primary_topics": note_json.get("primary_topics") or [],
    }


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
