"""Opt-in Bilibili discovery. Only an explicit Add request may start ingestion."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, Field, StrictBool

from .bilibili import COLLECTION_ARCHIVES_API, COLLECTION_PAGE_SIZE, BilibiliIngestor
from .ingest_common import READY_ITEM_STATUSES, SKIP_REINGEST_ITEM_STATUSES
from .utils import utc_now_iso

if TYPE_CHECKING:
    from .app import KnowledgeBaseApp

LOGGER = logging.getLogger(__name__)
INTERVAL = timedelta(hours=6)
MAX_SEASON_PAGES = 20
CREATOR_API = "https://api.bilibili.com/x/space/wbi/arc/search"


def _identity(target: str) -> tuple[str, str | None] | None:
    try:
        url = urlsplit(target)
    except ValueError:
        return None
    if url.scheme not in {"http", "https"} or url.netloc.lower() not in {
        "space.bilibili.com",
        "www.space.bilibili.com",
    }:
        return None
    match = re.fullmatch(r"/([1-9][0-9]{0,19})(?:/(?:upload/)?video|/lists/([1-9][0-9]{0,19}))?/?", url.path)
    if not match:
        return None
    mid, season = match.groups()
    if season and parse_qs(url.query, keep_blank_values=True).get("type") != ["season"]:
        return None
    return mid, season


class ListingError(RuntimeError):
    """Messages safe for display. Do not include request URLs or upstream text."""


def _video(raw: dict[str, Any]) -> dict[str, Any]:
    aid = str(raw.get("aid") or "")
    aid = aid if re.fullmatch(r"[1-9][0-9]{0,19}", aid) else None
    bvid = str(raw.get("bvid") or "")
    if re.fullmatch(r"BV[0-9A-Za-z]{1,30}", bvid):
        video_id = bvid
    elif aid:
        video_id = f"av{aid}"
    else:
        raise ListingError("B 站返回的视频标识无效")
    published = raw.get("pubdate") or raw.get("created")
    try:
        published_at = datetime.fromtimestamp(int(published), timezone.utc).isoformat() if published else None
    except (ValueError, TypeError, OverflowError, OSError):
        published_at = None
    return {
        "id": video_id,
        "aid": aid,
        "url": f"https://www.bilibili.com/video/{video_id}",
        "title": str(raw.get("title") or video_id),
        "published_at": published_at,
    }


def list_subscription_videos(bilibili: BilibiliIngestor, target: str) -> list[dict[str, Any]]:
    """Read the latest creator uploads or a complete, bounded season snapshot."""
    identity = _identity(target)
    if not identity:
        raise ListingError("不支持的 B 站空间或合集链接")
    mid, season = identity
    mixin_key = bilibili._wbi_mixin_key()
    if not mixin_key:
        raise ListingError("获取 B 站请求签名失败，请稍后重试")
    videos = []
    for page in range(1, MAX_SEASON_PAGES + 1):
        if season:
            params = {
                "mid": mid,
                "season_id": season,
                "page_num": str(page),
                "page_size": str(COLLECTION_PAGE_SIZE),
                "sort_reverse": "false",
                "web_location": "333.1387",
            }
        else:
            params = {"mid": mid, "order": "pubdate", "pn": "1", "ps": "30", "platform": "web"}
        url = bilibili._wbi_signed_url(COLLECTION_ARCHIVES_API if season else CREATOR_API, params, mixin_key=mixin_key)
        if not url:
            raise ListingError("B 站请求签名失败")
        result = bilibili._api_result_from_payload(bilibili._fetch_json_api(url))
        if result.code != 0:
            raise ListingError(f"B 站列表请求失败（{result.code}），请检查登录状态或稍后重试")
        data = result.data or {}
        if str(data.get("is_risk")).lower() in {"true", "1"}:
            raise ListingError("B 站限制了本次列表访问，请稍后重试")
        entries = data.get("archives") if season else (data.get("list") or {}).get("vlist")
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise ListingError("B 站返回的视频列表格式异常")
        videos.extend(_video(entry) for entry in entries)
        total = (data.get("page") or {}).get("total" if season else "count")
        if total is not None and len(videos) < int(total):
            if not entries:
                raise ListingError("B 站返回的视频列表不完整")
            if season:
                if int(total) > MAX_SEASON_PAGES * COLLECTION_PAGE_SIZE:
                    break
                continue
        if not season or total is not None or len(entries) < COLLECTION_PAGE_SIZE:
            return videos
    raise ListingError(f"合集超过订阅检查上限（{MAX_SEASON_PAGES} 页）")


@contextmanager
def _connection(kb: KnowledgeBaseApp) -> Iterator[sqlite3.Connection]:
    # Never share the ingest connection or hold a write transaction over network I/O.
    with closing(sqlite3.connect(kb.db.db_path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        yield db


def _init_schema(kb: KnowledgeBaseApp) -> None:
    # Register once during app construction, before requests or the polling worker run.
    kb.db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            preset_id TEXT PRIMARY KEY REFERENCES add_presets(preset_id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL DEFAULT 0,
            initialized INTEGER NOT NULL DEFAULT 0,
            last_checked_at TEXT,
            checking_since TEXT,
            error TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS subscription_videos (
            preset_id TEXT REFERENCES subscriptions(preset_id) ON DELETE CASCADE,
            id TEXT NOT NULL,
            aid TEXT,
            title TEXT NOT NULL,
            published_at TEXT,
            pending INTEGER NOT NULL,
            PRIMARY KEY(preset_id, id),
            UNIQUE(preset_id, aid)
        );
        CREATE INDEX IF NOT EXISTS idx_subscription_pending
            ON subscription_videos(preset_id) WHERE pending=1;
    """)


def _ago(interval: timedelta) -> str:
    return (datetime.now(timezone.utc) - interval).isoformat()


def _checking(row: sqlite3.Row) -> bool:
    # A crashed process must not block checks forever.
    return bool(row["checking_since"] and row["checking_since"] > _ago(timedelta(minutes=10)))


def _imported_ids(db: sqlite3.Connection) -> set[str]:
    """Resolve all aliases in one pass. Failed imports remain actionable."""
    imported = set()
    for status, url, bvid, aid in db.execute(
        """SELECT status, source_url, json_extract(source_native, '$.bvid'), json_extract(source_native, '$.aid')
           FROM items WHERE source_type='bilibili_video'"""
    ):
        if status not in READY_ITEM_STATUSES and status not in SKIP_REINGEST_ITEM_STATUSES:
            continue
        imported.update(str(key) for key in (bvid, aid) if key)
        if not bvid or not aid:
            match = re.match(r"https?://(?:www\.)?bilibili\.com/video/(BV[0-9A-Za-z]+|av[0-9]+)(?:[/?#]|$)", url)
            if match:
                imported.add(match.group(1).removeprefix("av"))
    return imported


def _subscriptions(db: sqlite3.Connection, preset_id: str | None = None) -> list[dict[str, Any]]:
    states = {}
    for row in db.execute(
        """SELECT p.preset_id, p.target, s.enabled, s.initialized, s.last_checked_at, s.error, s.checking_since
           FROM add_presets p LEFT JOIN subscriptions s USING(preset_id)
           WHERE ? IS NULL OR p.preset_id=? ORDER BY p.created_at DESC""",
        (preset_id, preset_id),
    ):
        if _identity(row["target"]):
            states[row["preset_id"]] = {
                "preset_id": row["preset_id"],
                "enabled": bool(row["enabled"]),
                "initialized": bool(row["initialized"]),
                "last_checked_at": row["last_checked_at"],
                "error": row["error"] or "",
                "checking": _checking(row),
                "pending": [],
            }
    if preset_id is not None and not states:
        raise HTTPException(404, "未找到可订阅的 B 站预设")
    videos = db.execute(
        """SELECT * FROM subscription_videos WHERE pending=1 AND (? IS NULL OR preset_id=?)
           ORDER BY published_at DESC, rowid DESC""",
        (preset_id, preset_id),
    ).fetchall()
    if videos:
        imported = _imported_ids(db)
        for video in videos:
            pid = video["preset_id"]
            if pid not in states or video["id"] in imported or video["aid"] in imported:
                continue
            states[pid]["pending"].append(
                {
                    "id": video["id"],
                    "title": video["title"],
                    "published_at": video["published_at"],
                    "url": f"https://www.bilibili.com/video/{video['id']}",
                }
            )
    return list(states.values())


def _check(kb: KnowledgeBaseApp, preset_id: str, started: str, target: str) -> None:
    error = ""
    try:
        videos = list_subscription_videos(kb.bilibili, target)
    except ListingError as exc:
        error = str(exc)
    except OSError:
        error = "访问 B 站失败，请检查网络或稍后重试"
    except Exception:
        error = "读取 B 站视频列表失败，请稍后重试"

    with _connection(kb) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT initialized FROM subscriptions WHERE preset_id=? AND checking_since=? AND enabled=1",
            (preset_id, started),
        ).fetchone()
        if not row:  # Deleted, disabled or superseded during the fetch.
            return
        if not error:
            # An older upload can enter the first page after a deletion. Seasons
            # differ: adding an old upload to a season is a genuine new entry.
            identity = _identity(target)
            if row["initialized"] and identity and not identity[1]:
                oldest = db.execute(
                    "SELECT min(published_at) FROM subscription_videos WHERE preset_id=?", (preset_id,)
                ).fetchone()[0]
                if oldest:
                    videos = [v for v in videos if not v["published_at"] or v["published_at"] >= oldest]
            db.executemany(
                """INSERT INTO subscription_videos(preset_id, id, aid, title, published_at, pending)
                   VALUES (:preset_id, :id, :aid, :title, :published_at, :pending)
                   ON CONFLICT DO UPDATE SET title=excluded.title,
                       aid=coalesce(excluded.aid, aid), published_at=coalesce(excluded.published_at, published_at)""",
                (dict(v, preset_id=preset_id, pending=row["initialized"]) for v in videos),
            )
        db.execute(
            """UPDATE subscriptions SET checking_since=NULL, last_checked_at=?, error=?,
                   initialized=initialized OR ? WHERE preset_id=?""",
            (utc_now_iso(), error, not error, preset_id),
        )


def _claim(db: sqlite3.Connection, preset_id: str, *, automatic: bool = False) -> tuple[str, str] | None:
    row = db.execute(
        """SELECT p.target, s.enabled, s.checking_since, s.last_checked_at
           FROM add_presets p LEFT JOIN subscriptions s USING(preset_id) WHERE p.preset_id=?""",
        (preset_id,),
    ).fetchone()
    if not row or not _identity(row["target"]):
        if automatic:
            return None
        raise HTTPException(404, "未找到可订阅的 B 站预设")
    if automatic and (not row["enabled"] or (row["last_checked_at"] or "") > _ago(INTERVAL)):
        return None
    if not row["enabled"]:
        raise HTTPException(409, "请先启用订阅")
    if _checking(row):
        return None
    started = utc_now_iso()
    db.execute("UPDATE subscriptions SET checking_since=? WHERE preset_id=?", (started, preset_id))
    return started, row["target"]


class SubscriptionSetting(BaseModel):
    enabled: StrictBool


class DismissRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


def register_subscription_routes(app: FastAPI, kb: KnowledgeBaseApp) -> None:
    _init_schema(kb)

    @app.get("/api/subscriptions")
    def list_subscriptions() -> dict[str, Any]:
        with _connection(kb) as db:
            return {"subscriptions": _subscriptions(db)}

    def schedule(preset_id: str, tasks: BackgroundTasks, enabled: bool | None = None) -> dict[str, Any]:
        with _connection(kb) as db:
            db.execute("BEGIN IMMEDIATE")
            if enabled is not None:
                change = db.execute(
                    """INSERT INTO subscriptions(preset_id, enabled)
                       SELECT preset_id, ? FROM add_presets WHERE preset_id=?
                       ON CONFLICT(preset_id) DO UPDATE SET enabled=excluded.enabled, checking_since=NULL
                       WHERE enabled<>excluded.enabled""",
                    (enabled, preset_id),
                )
                if not enabled or not change.rowcount:
                    return _subscriptions(db, preset_id)[0]
            claim = _claim(db, preset_id)
            if claim:
                tasks.add_task(_check, kb, preset_id, *claim)
            return _subscriptions(db, preset_id)[0]

    @app.put("/api/subscriptions/{preset_id}")
    def set_subscription(preset_id: str, request: SubscriptionSetting, tasks: BackgroundTasks) -> dict[str, Any]:
        return schedule(preset_id, tasks, request.enabled)

    @app.post("/api/subscriptions/{preset_id}/check")
    def check_subscription(preset_id: str, tasks: BackgroundTasks) -> dict[str, Any]:
        return schedule(preset_id, tasks)

    @app.post("/api/subscriptions/{preset_id}/dismiss")
    def dismiss_videos(preset_id: str, request: DismissRequest) -> dict[str, Any]:
        with _connection(kb) as db:
            db.executemany(
                "UPDATE subscription_videos SET pending=0 WHERE preset_id=? AND id=?",
                ((preset_id, video_id) for video_id in request.ids),
            )
            return _subscriptions(db, preset_id)[0]


def _due(kb: KnowledgeBaseApp) -> list[str]:
    with _connection(kb) as db:
        return [
            row[0]
            for row in db.execute(
                """SELECT preset_id FROM subscriptions WHERE enabled=1 AND
               (last_checked_at IS NULL OR last_checked_at<=?) ORDER BY last_checked_at""",
                (_ago(INTERVAL),),
            )
        ]


def _check_due(kb: KnowledgeBaseApp, preset_id: str) -> None:
    with _connection(kb) as db:
        db.execute("BEGIN IMMEDIATE")
        claim = _claim(db, preset_id, automatic=True)
    if claim:
        _check(kb, preset_id, *claim)


@asynccontextmanager
async def subscription_worker(kb: KnowledgeBaseApp) -> AsyncIterator[None]:
    stop = asyncio.Event()

    async def poll() -> None:
        while not stop.is_set():
            try:
                for preset_id in await asyncio.to_thread(_due, kb):
                    if stop.is_set():
                        break
                    await asyncio.to_thread(_check_due, kb, preset_id)
            except sqlite3.Error:
                LOGGER.warning("Subscription database unavailable, will retry next minute")
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    worker = asyncio.create_task(poll())
    try:
        yield
    finally:
        stop.set()
        await worker
