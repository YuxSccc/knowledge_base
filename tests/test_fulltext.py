from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from personal_kb.app import KnowledgeBaseApp
from personal_kb.fulltext import register_fulltext_routes
from personal_kb.library import Library


STAMP = "2026-09-01T16:30:00+00:00"
SEARCH = "/api/kb/search"
READ = "/api/kb/read/"


@pytest.fixture
def kb(tmp_path: Path):
    app = KnowledgeBaseApp(tmp_path)
    try:
        yield app
    finally:
        app.db.close()


def _client(kb):
    app = FastAPI()
    register_fulltext_routes(app, kb)
    return TestClient(app)


def _item(kb, item_id="doc", *, source="pdf_document", published=STAMP):
    kb.db.upsert_item(
        {
            "item_id": item_id,
            "canonical_key": item_id,
            "source_type": source,
            "source_url": "/private/path",
            "title": "资料名 " + item_id,
            "creator_id": None,
            "source_published_at": published,
            "source_published_at_raw": "private",
            "source_timezone": None,
            "ingested_at": STAMP,
            "group_key": None,
            "group_title": None,
            "sequence_no": None,
            "variant_label": None,
            "source_native": {"title_mode": "normalize"},
            "status": "extracted",
            "updated_at": STAMP,
        }
    )
    extracted = kb.paths.items_dir / item_id / "extracted"
    extracted.mkdir(parents=True)
    return extracted


def _note(kb, item_id="doc", *, version=3, summary="稳健", status="succeeded", creator="Alpha 研究组"):
    kb.db.upsert_normalized_note(
        {
            "note_id": "note_" + item_id,
            "item_id": item_id,
            "provider": "private",
            "model_name": "test",
            "status": status,
            "generated_at": STAMP,
            "updated_at": STAMP,
            "error_text": "private",
            "note_json": {
                "schema_version": version,
                "canonical_title": "研究纪要",
                "inferred_creator": creator,
                "source_url": "private",
                "doc_summary": summary,
                "canonical_terms": ["利差"],
                "topic_cards": [
                    {
                        "topic": "市场",
                        "summary": "成本",
                        "details": ["上涨", "回落"],
                        "evidence_refs": ["00:02:12"],
                        "tables": [
                            {
                                "title": "统计",
                                "columns": ["周期", "估值"],
                                "rows": [["上月", "5.0%"]],
                            }
                        ],
                    }
                ],
            },
        }
    )


@pytest.mark.parametrize("version", [2, 3])
def test_note_and_source_are_separate_hits_with_exact_unicode_offsets(kb, version):
    path = _item(kb) / "source_text.md"
    body = "### Page 6\n😀İ 上涨\n" + "过渡" * 180 + "\n### Page 7\n😀İ 上涨趋势，估值 5.0%\n"
    path.write_text(
        "# 资料名\n\n- Source: pdf_document\n- Source Ref: /private/path\n"
        "- Published At: private\n\n## Content\n\n" + body,
        encoding="utf-8",
    )
    _note(kb, version=version)
    client = _client(kb)
    assert client.get(SEARCH, params={"q": "上涨"}).json()["total"] == 1
    result = client.get(SEARCH, params={"scope": "all", "q": "上涨 5.0%"}).json()
    assert result["total"] == 2 and result["limit"] == 20 and result["offset"] == 0
    note, source = result["hits"]
    assert note["scope"] == "note" and note["location"] == "市场"
    assert source["scope"] == "source" and source["location"] == "Page 7"
    assert source["matches"] == 2 and "上涨趋势" in source["snippet"] and "5.0%" in source["snippet"]
    for hit in result["hits"]:
        assert set(hit) == {
            "item_id",
            "creator",
            "source_type",
            "published_at",
            "title",
            "scope",
            "start",
            "snippet",
            "location",
            "matches",
        }
        assert hit["title"] == "研究纪要" and hit["creator"] == "Alpha 研究组"
        read = client.get(READ + "doc", params={"scope": hit["scope"], "limit": 32000}).json()
        assert "private" not in json.dumps([hit, read])
        text = read["text"]
        assert text[hit["start"] :].startswith("上涨")
        if hit["scope"] == "note":
            assert "## 市场" in text and "利差" in text and "00:02:12" in text and "| 上月 | 5.0% |" in text
        else:
            assert text.endswith(body) and hit["start"] == text.rindex("上涨")
    assert client.get(SEARCH, params={"scope": "all", "q": "过渡 利差"}).json()["total"] == 0
    assert client.get(SEARCH, params={"scope": "all", "q": "private"}).json()["total"] == 0


def test_unprocessed_video_and_text_fallback_support_exact_paging(kb):
    folder = _item(kb, source="local_video")
    path = folder / "transcript.md"
    body = "[00:00:07] 前文😀\n[00:00:09] GPU 的 A+B\n"
    path.write_text("# 记录\n\n- Source URL: private\n- Model: private\n\n## Transcript\n\n" + body)
    (folder / "transcript.txt").write_text(
        "Title: 记录\nCreator: 名\nPublished At: private\nSource URL: private\n\n备用"
    )
    client = _client(kb)
    hit = client.get(SEARCH, params={"scope": "source", "q": "gPu a+b"}).json()["hits"][0]
    assert hit["location"] == "00:00:09"
    assert client.get(READ + "doc", params={"scope": "note"}).status_code == 404
    first = client.get(READ + "doc", params={"scope": "source", "limit": hit["start"]}).json()
    last = client.get(READ + "doc", params={"scope": "source", "start": first["next_start"]}).json()
    assert first["start"] == 0 and first["next_start"] == hit["start"]
    assert last["text"].startswith("GPU") and last["next_start"] is None
    assert first["total"] == last["total"] == len(first["text"] + last["text"])
    assert "private" not in first["text"]
    path.unlink()
    text = client.get(READ + "doc", params={"scope": "source"}).json()["text"]
    assert "备用" in text and "private" not in text
    assert client.get(SEARCH, params={"scope": "source", "q": "GPU"}).json()["total"] == 0


@pytest.mark.parametrize("scope", ["meta", "note", "source"])
def test_creator_matches_library_display_name_and_optional_contiguous_substring(kb, scope):
    for i, name in enumerate(["John Lee", "John Lee II", "Lee John", "John Kay Lee", "john lee"]):
        path = _item(kb, str(i))
        (path / "source_text.txt").write_text("稳健", encoding="utf-8")
        _note(kb, str(i), creator=name)
    library = Library(kb.db).list_items(page=1, creator="John Lee")
    expected = {row["item_id"] for row in library["items"]}
    assert expected == {"0"}
    client = _client(kb)
    params = {"q": "稳健", "scope": scope, "creator": "John Lee"}
    result = client.get(SEARCH, params=params).json()
    assert {row["item_id"] for row in result["hits"]} == expected
    partial = client.get(SEARCH, params={**params, "creator_match": "contains"}).json()
    assert {row["item_id"] for row in partial["hits"]} == {"0", "1", "4"}
    assert client.get(SEARCH, params={**params, "creator_match": "other"}).status_code == 422


def test_meta_filter_by_inclusive_shanghai_day_and_page(kb):
    for i, published in enumerate(["2026-09-01T15:59:59Z", STAMP, "2026-09-02T15:59:59Z", "2026-09-02T16:00:00Z"]):
        _item(kb, str(i), published=published)
        _note(kb, str(i))
    _item(kb, "raw", source="text_document")
    client = _client(kb)
    result = client.get(
        SEARCH,
        params={
            "scope": "meta",
            "creator": "pHa",
            "creator_match": "contains",
            "after": "2026-09-02",
            "before": "2026-09-02",
            "source": "pdf_document",
            "offset": 1,
            "limit": 1,
        },
    ).json()
    assert result["total"] == 2 and result["offset"] == result["limit"] == 1
    assert [hit["item_id"] for hit in result["hits"]] == ["1"]
    assert result["hits"][0]["has_note"] is True
    raw = client.get(SEARCH, params={"scope": "meta", "q": "资料名 raw"}).json()
    assert raw["total"] == 1 and raw["hits"][0]["has_note"] is False
    assert client.get(SEARCH, params={"scope": "meta", "q": "private"}).json()["total"] == 0
    assert client.get(SEARCH, params={"scope": "meta", "source": "text_document"}).json()["total"] == 1
    assert not (kb.paths.data_dir / "fulltext.sqlite").exists()


def test_refresh_same_timestamp_notes_failed_notes_and_deleted_items(kb):
    (_item(kb) / "source_text.txt").write_text("[Page 8]\n导入")
    _note(kb)
    client = _client(kb)
    assert client.get(SEARCH, params={"q": "稳健"}).json()["total"] == 1
    _note(kb, summary="进取")
    assert client.get(SEARCH, params={"q": "进取"}).json()["total"] == 1
    with sqlite3.connect(kb.paths.meta_db) as other:
        other.execute("UPDATE normalized_notes SET status='failed'")
    assert client.get(SEARCH, params={"q": "进取"}).json()["total"] == 0
    assert client.get(READ + "doc", params={"scope": "note"}).status_code == 404
    assert client.get(SEARCH, params={"scope": "source", "q": "导"}).json()["hits"][0]["location"] == "Page 8"
    kb.db.delete_items(["doc"])
    assert client.get(SEARCH, params={"scope": "source", "q": "导"}).json()["total"] == 0
    assert client.get(READ + "doc", params={"scope": "source"}).status_code == 404


def test_reuse_sources_in_memory_only_then_revalidate(kb):
    path = _item(kb) / "source_text.md"
    path.write_text("首版")
    client = _client(kb)
    params = {"scope": "source", "q": "版"}
    with ThreadPoolExecutor(max_workers=5) as workers:
        assert all(workers.map(lambda _: client.get(SEARCH, params=params).json()["total"], range(10)))
    with patch("personal_kb.fulltext._read_source", side_effect=AssertionError("reread unchanged file")):
        assert client.get(SEARCH, params=params).json()["total"] == 1
    assert not (kb.paths.data_dir / "fulltext.sqlite").exists()
    replacement = path.with_suffix(".tmp")
    replacement.write_text("新版")
    replacement.replace(path)
    assert "新版" in client.get(SEARCH, params=params).json()["hits"][0]["snippet"]
    path.unlink()
    assert client.get(SEARCH, params=params).json()["total"] == 0


@pytest.mark.parametrize("component", ["items", "doc", "extracted", "source_text.md"])
def test_never_follow_links_below_managed_data_root(kb, component):
    path = _item(kb) / "source_text.md"
    path.write_text("文字")
    client = _client(kb)
    params = {"scope": "source", "q": "文字"}
    assert client.get(SEARCH, params=params).json()["total"] == 1
    target = next(p for p in (path, *path.parents) if p.name == component)
    moved = target.rename(kb.root / "outside")
    target.symlink_to(moved)
    assert client.get(SEARCH, params=params).json()["total"] == 0
    assert client.get(READ + "doc", params={"scope": "source"}).status_code == 404


def test_invalid_parameters_and_unregistered_paths(kb):
    client = _client(kb)
    for params in [
        {},
        {"scope": "all", "q": " "},
        {"scope": "unknown"},
        {"scope": "meta", "after": "2026-02-30"},
        {"q": "a", "limit": 0},
        {"q": "a", "after": "2026-01-02", "before": "2026-01-01"},
    ]:
        assert client.get(SEARCH, params=params).status_code == 422
    assert client.get(READ + "doc", params={"scope": "meta"}).status_code == 422
    assert client.get(READ + "doc", params={"scope": "source", "start": -1}).status_code == 422
    assert client.get(READ + "..%2Fprivate", params={"scope": "source"}).status_code == 404


def test_nearby_terms_prefer_the_same_paragraph_and_show_the_right_timestamp(kb):
    path = _item(kb) / "transcript.md"
    body = "[00:00:10] 资本市场\n\n[00:02:00] 价格\n[00:02:10] 资本的价格。"
    path.write_text(body)
    (hit,) = _client(kb).get(SEARCH, params={"scope": "source", "q": "资本 价格"}).json()["hits"]
    assert hit["start"] == body.rindex("资本")
    assert hit["location"] == "00:02:10" and hit["matches"] == 2


def test_managed_data_symlink_works(tmp_path):
    storage = tmp_path / "storage"
    storage.mkdir()
    (tmp_path / "data").symlink_to(storage)
    kb = KnowledgeBaseApp(tmp_path)
    try:
        (_item(kb) / "source_text.txt").write_text("可读")
        assert _client(kb).get(SEARCH, params={"scope": "source", "q": "可读"}).json()["total"] == 1
    finally:
        kb.db.close()


def test_reader_sees_only_committed_notes_then_observes_changes(kb):
    _item(kb)
    _note(kb)
    client = _client(kb)
    kb.db.conn.execute("UPDATE normalized_notes SET status='failed'")
    assert client.get(SEARCH, params={"q": "稳健"}).json()["total"] == 1
    kb.db.conn.rollback()
    assert client.get(SEARCH, params={"q": "稳健"}).json()["total"] == 1
    kb.db.conn.execute("UPDATE normalized_notes SET status='failed'")
    kb.db.conn.commit()
    assert client.get(SEARCH, params={"q": "稳健"}).json()["total"] == 0


def test_meta_includes_library_summary_but_no_private_or_card_data(kb):
    _item(kb)
    _note(kb, summary="独有摘要")
    client = _client(kb)
    (hit,) = client.get(SEARCH, params={"scope": "meta", "q": "独有摘要"}).json()["hits"]
    assert "独有摘要" in hit["snippet"]
    assert client.get(SEARCH, params={"scope": "meta", "q": "回落"}).json()["total"] == 0


def test_prefer_complete_timestamped_video_transcript_over_txt_and_sparse(kb):
    folder = _item(kb, source="youtube_video")
    (folder / "transcript_sparse.md").write_text("稀疏")
    txt = folder / "transcript.txt"
    txt.write_text("无时间点")
    md = folder / "transcript.md"
    md.write_text("[00:01:23] 细节")
    client = _client(kb)

    def read():
        return client.get(READ + "doc", params={"scope": "source"})

    assert read().json()["text"] == "[00:01:23] 细节"
    md.unlink()
    assert read().json()["text"] == "无时间点"
    txt.unlink()
    assert read().status_code == 404


def test_cold_source_load_does_not_block_notes_or_metadata(kb):
    (_item(kb) / "source_text.md").write_text("原文")
    _note(kb)
    client = _client(kb)
    started, released = Event(), Event()

    def wait_for_release(*args):
        started.set()
        assert released.wait(5)
        return "原文"

    with patch("personal_kb.fulltext._read_source", side_effect=wait_for_release), ThreadPoolExecutor() as pool:
        pending = pool.submit(client.get, SEARCH, params={"scope": "source", "q": "原文"})
        try:
            assert started.wait(5)
            assert client.get(SEARCH, params={"scope": "meta"}).json()["total"] == 1
            assert client.get(SEARCH, params={"q": "稳健"}).json()["total"] == 1
            assert client.get(READ + "doc").status_code == 200
        finally:
            released.set()
        assert pending.result().json()["total"] == 1
