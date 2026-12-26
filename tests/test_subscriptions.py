from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from personal_kb import subscriptions
from personal_kb.app import KnowledgeBaseApp

SPACE = "https://space.bilibili.com/123/upload/video?spm_id_from=333"
SEASON = "https://space.bilibili.com/123/lists/456?type=season"
ROOT = "/api/subscriptions"


def video(n, **kwargs):
    return {"bvid": f"BV{n:010d}", "aid": n, "title": f"视频 {n}", "created": 1700000000 + n, **kwargs}


def uploads(*videos):
    return {"code": 0, "data": {"list": {"vlist": list(videos)}, "page": {"count": len(videos)}}}


def collection(*videos, total=None):
    return {"code": 0, "data": {"archives": list(videos), "page": {"total": total or len(videos)}}}


def preset(kb, pid, url):
    kb.db.insert_add_preset(dict(preset_id=pid, label=pid, target=url, created_at="a", updated_at="a"))


@pytest.fixture
def kb(tmp_path: Path, monkeypatch):
    app = KnowledgeBaseApp(tmp_path)
    monkeypatch.setattr(app.bilibili, "_wbi_mixin_key", lambda: "dummy")
    monkeypatch.setattr(app.bilibili, "_fetch_json_api", Mock(side_effect=AssertionError("unexpected API request")))
    monkeypatch.setattr(app.bilibili, "_bbdown_binary", Mock(side_effect=AssertionError("unexpected download")))
    preset(app, "up", SPACE)
    preset(app, "season", SEASON)
    yield app
    app.bilibili._bbdown_binary.assert_not_called()
    app.db.conn.close()


def client(kb):
    app = FastAPI()
    subscriptions.register_subscription_routes(app, kb)
    return TestClient(app)


def state(c, pid="up"):
    return next(s for s in c.get(ROOT).json()["subscriptions"] if s["preset_id"] == pid)


def enable(c, pid="up", enabled=True):
    response = c.put(f"{ROOT}/{pid}", json={"enabled": enabled})
    response.raise_for_status()
    return response.json()


def check(c, pid="up"):
    response = c.post(f"{ROOT}/{pid}/check")
    response.raise_for_status()
    return state(c, pid)


def test_only_explicit_seasons_and_spaces_are_available_and_opt_in(kb):
    for i, target in enumerate(
        [
            "https://space.bilibili.com.evil.test/123",
            "https://evil@space.bilibili.com/123",
            "https://space.bilibili.com:8080/123",
            "https://space.bilibili.com/123/fans",
            "file://space.bilibili.com/123",
            "https://www.bilibili.com/video/BV123",
            SEASON.replace("season", "series"),
            SEASON.split("?")[0],
            SEASON + "&type=series",
            "https://[",
            "https://space.bilibili.com/123;other",
            "https://space.bilibili.com/0",
        ]
    ):
        preset(kb, str(i), target)
    c = client(kb)
    assert {s["preset_id"] for s in c.get(ROOT).json()["subscriptions"]} == {"up", "season"}
    assert state(c) == dict(
        preset_id="up", enabled=False, initialized=False, last_checked_at=None, checking=False, error="", pending=[]
    )
    assert c.post(f"{ROOT}/up/check").status_code == 409
    assert c.put(f"{ROOT}/0", json={"enabled": True}).status_code == 404
    kb.bilibili._fetch_json_api.assert_not_called()


def test_video_discovery_is_metadata_only_and_season_uses_its_own_pages(kb, monkeypatch):
    fetch = kb.bilibili._fetch_json_api
    monkeypatch.setattr(subscriptions, "COLLECTION_PAGE_SIZE", 2)
    fetch.side_effect = [
        uploads(video(3, jump_url="https://evil.test/")),
        collection(video(1), video(2), total=3),
        collection({"aid": 3, "pubdate": 1700000003}, total=3),
    ]
    listed = subscriptions.list_subscription_videos(kb.bilibili, SPACE)
    assert listed == [
        dict(
            id="BV0000000003",
            title="视频 3",
            aid="3",
            url="https://www.bilibili.com/video/BV0000000003",
            published_at="2023-11-14T22:13:23+00:00",
        )
    ]
    season = subscriptions.list_subscription_videos(kb.bilibili, SEASON)
    assert [v["id"] for v in season] == ["BV0000000001", "BV0000000002", "av3"]
    assert season[-1]["published_at"] == listed[0]["published_at"]
    up, first, second = [urlsplit(c.args[0]) for c in fetch.call_args_list]
    assert up.path.endswith("/space/wbi/arc/search") and parse_qs(up.query)["order"] == ["pubdate"]
    assert first.path == second.path and first.path.endswith("/seasons_archives_list")
    assert parse_qs(first.query)["season_id"] == ["456"] and parse_qs(second.query)["page_num"] == ["2"]
    assert {u.hostname for u in (up, first, second)} == {"api.bilibili.com"}


def test_persistent_baseline_dismissal_aliases_and_isolation(kb):
    c = client(kb)
    fetch = kb.bilibili._fetch_json_api
    fetch.side_effect = [
        uploads(video(1)),
        collection({"aid": 1}),
        uploads(video(2), video(1), video(2)),
        collection(video(2), video(1)),
        uploads(video(3), video(2), video(1)),
        uploads(video(3), video(2)),
    ]
    assert enable(c)["checking"]
    assert state(c)["initialized"] and not state(c)["pending"]
    enable(c, "season")
    assert [v["title"] for v in check(c)["pending"]] == ["视频 2"]
    assert [v["title"] for v in check(c, "season")["pending"]] == ["视频 2"]
    ignored = c.post(f"{ROOT}/up/dismiss", json={"ids": ["BV0000000002", "BV0000000003"]})
    assert ignored.json()["pending"] == []
    assert len(state(c, "season")["pending"]) == 1
    c = client(kb)
    assert [v["title"] for v in check(c)["pending"]] == ["视频 3"]
    enable(c, enabled=False)
    assert not state(c)["enabled"]
    enable(c)
    assert [v["title"] for v in state(c)["pending"]] == ["视频 3"]
    assert fetch.call_count == 6


def test_failures_are_safe_and_never_advance_baseline(kb):
    c = client(kb)
    kb.bilibili._fetch_json_api.side_effect = [
        {"code": -352, "message": "SESSDATA=secret"},
        uploads(video(1)),
        uploads(video(2)),
        TimeoutError("cookie=secret"),
        {"code": 0, "data": {}},
        uploads(video(3)),
    ]
    enable(c)
    first = state(c)
    assert not first["initialized"] and "-352" in first["error"] and "secret" not in first["error"]
    assert check(c)["pending"] == []
    assert len(check(c)["pending"]) == 1
    for _ in range(2):
        failure = check(c)
        assert failure["initialized"] and failure["error"] and "secret" not in failure["error"]
        assert not failure["checking"] and failure["last_checked_at"] and len(failure["pending"]) == 1
    result = check(c)
    assert not result["error"] and [v["title"] for v in result["pending"]] == ["视频 3", "视频 2"]


def test_imported_videos_are_filtered_dynamically_and_failed_imports_can_retry(kb):
    c = client(kb)
    kb.bilibili._fetch_json_api.side_effect = [uploads(), uploads(video(3), video(2), video(1))]
    enable(c)
    assert len(check(c)["pending"]) == 3
    with kb.db.conn as db:
        db.executemany(
            """INSERT INTO items(item_id, source_type, canonical_key, source_url, title, source_published_at,
                                 source_published_at_raw, ingested_at, source_native, status, updated_at)
               VALUES (?, 'bilibili_video', ?, '', '', '', '', '', ?, ?, '')""",
            [
                ("a", "a", json.dumps({"bvid": "BV0000000001"}), "transcribed"),
                ("b", "b", json.dumps({"aid": 2}), "downloaded"),
                ("c", "c", json.dumps({"aid": "3"}), "failed"),
            ],
        )
    assert [v["title"] for v in state(c)["pending"]] == ["视频 3"]
    kb.db.set_item_status("c", "normalized", "now")
    assert state(c)["pending"] == []


def test_concurrent_checks_coalesce_and_deleted_preset_cannot_reappear(kb):
    c = client(kb)
    started, release = Event(), Event()

    def fetch(url):
        started.set()
        assert release.wait(5)
        return uploads(video(1))

    kb.bilibili._fetch_json_api.side_effect = fetch
    with ThreadPoolExecutor(1) as pool:
        request = pool.submit(enable, c)
        try:
            assert started.wait(3)
            assert check(c)["checking"]
            kb.db.delete_add_preset("up")
        finally:
            release.set()
        request.result()
    kb.bilibili._fetch_json_api.assert_called_once()
    preset(kb, "up", SPACE)
    assert not state(c)["enabled"] and not state(c)["initialized"]


def test_worker_checks_only_due_enabled_presets_and_stops(kb):
    c = client(kb)
    kb.bilibili._fetch_json_api.side_effect = [uploads(video(1)), collection(video(1)), uploads(video(2))]
    enable(c)
    enable(c, "season")
    with kb.db.conn as db:
        db.execute("UPDATE subscriptions SET last_checked_at='2000-01-01T00:00:00+00:00' WHERE preset_id='up'")

    async def run():
        async with subscriptions.subscription_worker(kb):
            for _ in range(100):
                if state(c)["pending"]:
                    break
                await asyncio.sleep(0.01)
            assert len(state(c)["pending"]) == 1
        async with subscriptions.subscription_worker(kb):
            await asyncio.sleep(0.03)

    asyncio.run(run())
    assert kb.bilibili._fetch_json_api.call_count == 3


def test_creator_deletion_does_not_surface_older_uploads_but_seasons_allow_old_additions(kb):
    c = client(kb)
    kb.bilibili._fetch_json_api.side_effect = [
        uploads(video(3), video(2)),
        uploads(video(4), video(2), video(1)),
        collection(video(2)),
        collection(video(2), video(1)),
    ]
    enable(c)
    assert [v["title"] for v in check(c)["pending"]] == ["视频 4"]
    enable(c, "season")
    assert [v["title"] for v in check(c, "season")["pending"]] == ["视频 1"]


def test_unreliable_or_oversized_lists_cannot_become_a_baseline(kb):
    c = client(kb)
    restricted = uploads()
    restricted["data"]["is_risk"] = True
    fetch = kb.bilibili._fetch_json_api
    fetch.side_effect = [
        restricted,
        collection(video(1), total=601),
        collection(video(1), total=2),
        {"code": -352},
        collection(video(1), video(2)),
    ]
    enable(c)
    assert not state(c)["initialized"] and state(c)["error"]
    enable(c, "season")
    assert fetch.call_count == 2
    assert not state(c, "season")["initialized"] and "上限" in state(c, "season")["error"]
    assert not check(c, "season")["initialized"]
    last = check(c, "season")
    assert last["initialized"] and not last["pending"] and not last["error"]


def test_disabled_subscription_discards_late_check_results(kb):
    c = client(kb)

    def disable_during_fetch(url):
        enable(c, enabled=False)
        return uploads(video(1))

    kb.bilibili._fetch_json_api.side_effect = disable_during_fetch
    enable(c)
    assert not state(c)["initialized"] and not state(c)["checking"] and not state(c)["enabled"]


def test_repeated_enable_is_idempotent_and_abandoned_check_can_retry(kb):
    c = client(kb)
    fetch = kb.bilibili._fetch_json_api
    fetch.side_effect = [uploads(video(1)), uploads(video(2))]
    enable(c)
    assert not enable(c)["checking"]
    assert fetch.call_count == 1
    with kb.db.conn as db:
        db.execute("UPDATE subscriptions SET checking_since='2000-01-01T00:00:00+00:00' WHERE preset_id='up'")
    assert not state(c)["checking"]
    assert len(check(c)["pending"]) == 1


def test_video_already_imported_by_canonical_url_without_native_ids(kb):
    c = client(kb)
    kb.bilibili._fetch_json_api.side_effect = [uploads(), uploads(video(2), video(1))]
    enable(c)
    with kb.db.conn as db:
        db.executemany(
            """INSERT INTO items(item_id, source_type, canonical_key, source_url, title, source_published_at,
                                 source_published_at_raw, ingested_at, status, updated_at)
               VALUES (?, 'bilibili_video', ?, ?, '', '', '', '', 'normalized', '')""",
            [
                ("a", "a", "https://www.bilibili.com/video/BV0000000001?p=2"),
                ("b", "b", "https://www.bilibili.com/video/av2/"),
            ],
        )
    assert check(c)["pending"] == []
