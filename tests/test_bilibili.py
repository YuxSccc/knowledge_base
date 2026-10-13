from __future__ import annotations

from pathlib import Path
from typing import Any

from personal_kb.bilibili import BilibiliApiResult, BilibiliIngestor, PageInfo, VideoInspection
from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database


def _settings() -> Settings:
    return Settings(
        bbdown_path=None,
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        asr_model="turbo",
        asr_device="cpu",
        asr_compute_type="float16",
        asr_beam_size=5,
        asr_vad_filter=True,
        sparse_timestamp_seconds=30,
        llm_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        llm_api_key="test-key",
        llm_model="qwen3.5-plus",
        llm_temperature=0.0,
        llm_timeout_seconds=30,
        llm_batch_completion_window="24h",
        llm_debug_prompt="",
        zsxq_access_token="",
        zsxq_user_agent="",
    )


def _ingestor(tmp_path: Path) -> BilibiliIngestor:
    paths = AppPaths.from_root(tmp_path)
    paths.ensure()
    return BilibiliIngestor(root=tmp_path, paths=paths, settings=_settings(), db=Database(paths.meta_db))


def _api_payload(*, exclusive: bool, playable: bool) -> dict[str, Any]:
    return {
        "aid": 123,
        "bvid": "BV1abcDEF123",
        "title": "付费测试视频",
        "pubdate": 1_775_000_000,
        "duration": 1800,
        "is_upower_exclusive": exclusive,
        "is_upower_play": playable,
        "owner": {
            "mid": 42,
            "name": "测试 UP",
        },
        "pages": [
            {
                "page": 1,
                "cid": 456,
                "part": "正片",
                "duration": 1800,
            }
        ],
    }


def _api_result(*, exclusive: bool, playable: bool) -> BilibiliApiResult:
    return BilibiliApiResult(code=0, message=None, data=_api_payload(exclusive=exclusive, playable=playable))


def _cheese_payload(*, playable: bool) -> dict[str, Any]:
    return {
        "source_kind": "bilibili_cheese",
        "aid": "cheese:1907885",
        "bvid": None,
        "title": "课程测试",
        "pubdate": 1_775_000_000,
        "duration": 1800,
        "is_upower_exclusive": True,
        "is_upower_play": playable,
        "cheese_ep_id": "1907885",
        "cheese_season_id": 100,
        "cheese_source_aid": "987654",
        "owner": {
            "mid": 42,
            "name": "测试讲师",
        },
        "pages": [
            {
                "page": 1,
                "cid": "456",
                "part": "正片",
                "duration": 1800,
            }
        ],
    }


def test_no_permission_upower_video_is_marked_ignored_without_bbdown(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(ingestor, "_fetch_api_result", lambda bvid, aid: _api_result(exclusive=True, playable=False))
    monkeypatch.setattr(
        ingestor,
        "inspect",
        lambda url: (_ for _ in ()).throw(AssertionError("BBDown inspect should not run for no-permission videos")),
    )

    results = ingestor.add("https://www.bilibili.com/video/BV1abcDEF123")

    assert results == [
        {
            "item_id": results[0]["item_id"],
            "title": "付费测试视频 [P1] 正片",
            "status": "skipped",
            "reason": "bilibili_no_permission",
            "source_url": "https://www.bilibili.com/video/BV1abcDEF123",
            "group_key": "bilibili:group:BV1abcDEF123",
        }
    ]
    item = ingestor.db.get_item(results[0]["item_id"])
    assert item is not None
    assert item["status"] == "ignored"
    assert item["source_native"]["restriction"]["is_upower_exclusive"] is True
    assert item["source_native"]["restriction"]["is_upower_play"] is False


def test_authorized_upower_video_uses_normal_ingest(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(ingestor, "_fetch_api_result", lambda bvid, aid: _api_result(exclusive=True, playable=True))
    calls: list[str] = []

    def fake_inspect(url: str) -> VideoInspection:
        calls.append(url)
        return VideoInspection(
            source_url=url,
            bvid="BV1abcDEF123",
            aid="123",
            title="付费测试视频",
            published_at_raw="2026-04-01 10:00:00 +0800",
            published_at_iso="2026-04-01T10:00:00+08:00",
            source_timezone="+08:00",
            up_url="https://space.bilibili.com/42",
            creator_name="测试 UP",
            up_mid="42",
            api_payload=_api_payload(exclusive=True, playable=True),
            pages=[PageInfo(page=1, cid="456", part_title="正片", duration_seconds=1800)],
            bbdown_stdout="",
        )

    monkeypatch.setattr(ingestor, "inspect", fake_inspect)
    monkeypatch.setattr(ingestor, "_ingest_page", lambda *args, **kwargs: {"status": "transcribed"})

    assert ingestor.add("https://www.bilibili.com/video/BV1abcDEF123") == [{"status": "transcribed"}]
    assert calls == ["https://www.bilibili.com/video/BV1abcDEF123"]


def test_free_video_uses_normal_ingest(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(ingestor, "_fetch_api_result", lambda bvid, aid: _api_result(exclusive=False, playable=False))
    called = False

    def fake_inspect(url: str) -> VideoInspection:
        nonlocal called
        called = True
        return VideoInspection(
            source_url=url,
            bvid="BV1abcDEF123",
            aid="123",
            title="免费视频",
            published_at_raw="2026-04-01 10:00:00 +0800",
            published_at_iso="2026-04-01T10:00:00+08:00",
            source_timezone="+08:00",
            up_url="https://space.bilibili.com/42",
            creator_name="测试 UP",
            up_mid="42",
            api_payload=_api_payload(exclusive=False, playable=False),
            pages=[PageInfo(page=1, cid="456", part_title="正片", duration_seconds=1800)],
            bbdown_stdout="",
        )

    monkeypatch.setattr(ingestor, "inspect", fake_inspect)
    monkeypatch.setattr(ingestor, "_ingest_page", lambda *args, **kwargs: {"status": "transcribed"})

    assert ingestor.add("https://www.bilibili.com/video/BV1abcDEF123") == [{"status": "transcribed"}]
    assert called is True


def test_no_permission_preflight_does_not_overwrite_existing_ready_item(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    now = "2026-04-01T10:00:00+08:00"
    ingestor.db.upsert_item(
        {
            "item_id": "item_existing_bili",
            "source_type": "bilibili_video",
            "canonical_key": "bilibili:item:BV1abcDEF123:456",
            "source_url": "https://www.bilibili.com/video/BV1abcDEF123",
            "title": "已导入视频",
            "creator_id": None,
            "source_published_at": now,
            "source_published_at_raw": now,
            "source_timezone": "+08:00",
            "ingested_at": now,
            "group_key": "bilibili:group:BV1abcDEF123",
            "group_title": "已导入视频",
            "sequence_no": 1,
            "variant_label": None,
            "source_native": {"platform": "bilibili", "bvid": "BV1abcDEF123", "aid": "123", "cid": "456"},
            "status": "transcribed",
            "updated_at": now,
        }
    )
    monkeypatch.setattr(ingestor, "_fetch_api_result", lambda bvid, aid: _api_result(exclusive=True, playable=False))

    results = ingestor.add("https://www.bilibili.com/video/BV1abcDEF123")

    assert results[0]["reason"] == "already_ingested"
    assert ingestor.db.get_item("item_existing_bili")["status"] == "transcribed"


def test_api_not_found_video_is_marked_ignored_without_bbdown(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(ingestor, "_fetch_api_result", lambda bvid, aid: BilibiliApiResult(code=-404, message="啥都木有", data=None))
    monkeypatch.setattr(
        ingestor,
        "inspect",
        lambda url: (_ for _ in ()).throw(AssertionError("BBDown inspect should not run for API 404 videos")),
    )

    results = ingestor.add("https://www.bilibili.com/video/av114183500728824")

    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "bilibili_api_not_found"
    item = ingestor.db.get_item(results[0]["item_id"])
    assert item is not None
    assert item["status"] == "ignored"
    assert item["source_native"]["aid"] == "114183500728824"
    assert item["source_native"]["restriction"]["api_code"] == -404


def test_no_permission_cheese_video_is_marked_ignored_without_bbdown(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(
        ingestor,
        "_fetch_api_result",
        lambda bvid, aid: BilibiliApiResult(code=-403, message="访问权限不足", data=_cheese_payload(playable=False)),
    )
    monkeypatch.setattr(
        ingestor,
        "inspect",
        lambda url: (_ for _ in ()).throw(AssertionError("BBDown inspect should not run for no-permission courses")),
    )

    results = ingestor.add("https://www.bilibili.com/cheese/play/ep1907885")

    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "bilibili_no_permission"
    assert results[0]["source_url"] == "https://www.bilibili.com/cheese/play/ep1907885"
    item = ingestor.db.get_item(results[0]["item_id"])
    assert item is not None
    assert item["status"] == "ignored"
    assert item["source_native"]["aid"] == "cheese:1907885"
    assert item["source_native"]["restriction"]["api_code"] == -403


def test_authorized_cheese_video_uses_normal_ingest(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(
        ingestor,
        "_fetch_api_result",
        lambda bvid, aid: BilibiliApiResult(code=0, message=None, data=_cheese_payload(playable=True)),
    )
    calls: list[str] = []

    def fake_inspect(url: str) -> VideoInspection:
        calls.append(url)
        return VideoInspection(
            source_url=url,
            bvid=None,
            aid="cheese:1907885",
            title="课程测试",
            published_at_raw="2026-04-01 10:00:00 +0800",
            published_at_iso="2026-04-01T10:00:00+08:00",
            source_timezone="+08:00",
            up_url="https://space.bilibili.com/42",
            creator_name="测试讲师",
            up_mid="42",
            api_payload=_cheese_payload(playable=True),
            pages=[PageInfo(page=1, cid="456", part_title="正片", duration_seconds=1800)],
            bbdown_stdout="",
        )

    monkeypatch.setattr(ingestor, "inspect", fake_inspect)
    monkeypatch.setattr(ingestor, "_ingest_page", lambda *args, **kwargs: {"status": "transcribed"})

    assert ingestor.add("https://www.bilibili.com/cheese/play/ep1907885") == [{"status": "transcribed"}]
    assert calls == ["https://www.bilibili.com/cheese/play/ep1907885"]


def test_space_lesson_urls_are_converted_to_cheese_urls(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(
        ingestor,
        "_space_lesson_url_overrides",
        lambda space_url, expected_count: {
            "aid:114183500728824": "https://www.bilibili.com/cheese/play/ep1564748",
        },
    )

    result = ingestor._apply_space_lesson_url_overrides(
        "https://space.bilibili.com/504018708",
        [
            "https://www.bilibili.com/video/av114183500728824",
            "https://www.bilibili.com/video/BV1freeVideo",
        ],
    )

    assert result == [
        "https://www.bilibili.com/cheese/play/ep1564748",
        "https://www.bilibili.com/video/BV1freeVideo",
    ]


def test_collection_url_identity_is_parsed_only_for_space_lists(tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)

    assert ingestor.parse_collection_identity(
        "https://space.bilibili.com/3461580035459135/lists/1861028?type=season"
    ) == ("3461580035459135", "1861028")
    assert ingestor.parse_collection_identity("https://space.bilibili.com/3461580035459135") is None
    assert ingestor.parse_collection_identity("https://space.bilibili.com/3461580035459135/lists/not-a-number") is None


def test_collection_listing_paginates_and_returns_only_collection_archives(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    requested_urls: list[str] = []
    monkeypatch.setattr("personal_kb.bilibili.COLLECTION_PAGE_SIZE", 2)
    monkeypatch.setattr(ingestor, "_wbi_mixin_key", lambda: "test-mixin-key")
    payloads = [
        {
            "code": 0,
            "data": {
                "archives": [
                    {"bvid": "BV1collection01"},
                    {"aid": 123456},
                ],
                "page": {"total": 3},
            },
        },
        {
            "code": 0,
            "data": {
                "archives": [{"bvid": "BV1collection03"}],
                "page": {"total": 3},
            },
        },
    ]

    monkeypatch.setattr(
        ingestor,
        "_wbi_signed_url",
        lambda base_url, params, **kwargs: f"{base_url}?page_num={params['page_num']}",
    )

    def fake_fetch(url: str) -> dict[str, Any]:
        requested_urls.append(url)
        return payloads.pop(0)

    monkeypatch.setattr(ingestor, "_fetch_json_api", fake_fetch)

    assert ingestor.list_collection_videos(
        "https://space.bilibili.com/3461580035459135/lists/1861028?type=season"
    ) == [
        "https://www.bilibili.com/video/BV1collection01",
        "https://www.bilibili.com/video/av123456",
        "https://www.bilibili.com/video/BV1collection03",
    ]
    assert requested_urls == [
        "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list?page_num=1",
        "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list?page_num=2",
    ]


def test_collection_listing_never_falls_back_to_creator_videos(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    monkeypatch.setattr(ingestor, "_wbi_mixin_key", lambda: "test-mixin-key")
    monkeypatch.setattr(
        ingestor,
        "_fetch_json_api",
        lambda url: {"code": -352, "message": "risk control"},
    )
    monkeypatch.setattr(
        ingestor,
        "list_creator_videos",
        lambda url: (_ for _ in ()).throw(AssertionError("must not fall back to the creator space")),
    )

    try:
        ingestor.list_collection_videos(
            "https://space.bilibili.com/3461580035459135/lists/1861028?type=season"
        )
    except RuntimeError as exc:
        assert "collection" in str(exc)
    else:
        raise AssertionError("collection API failure should be reported")


def test_cheese_identity_and_canonical_url(tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)

    assert ingestor._parse_video_identity("https://www.bilibili.com/cheese/play/ep1907885") == (
        None,
        "cheese:1907885",
    )
    assert (
        ingestor._canonical_source_url(None, "cheese:1907885", 1, "fallback")
        == "https://www.bilibili.com/cheese/play/ep1907885"
    )


def test_bbdown_download_retries_without_multithread_on_server_error(monkeypatch, tmp_path: Path) -> None:
    ingestor = _ingestor(tmp_path)
    calls: list[list[str]] = []

    def fake_run_command(args: list[str], **kwargs: Any) -> Any:
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("服务器可能并不支持多线程下载, 请使用 --multi-thread false 关闭多线程")
        class Result:
            stdout = ""

        return Result()

    monkeypatch.setattr("personal_kb.bilibili.run_command", fake_run_command)

    ingestor._run_bbdown_with_multithread_fallback(["BBDown", "--skip-cover", "https://example.test/video"])

    assert len(calls) == 2
    assert "--multi-thread" not in calls[0]
    assert calls[1] == ["BBDown", "--multi-thread", "false", "--skip-cover", "https://example.test/video"]
