from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from personal_kb.db import Database
from personal_kb.library import Library, item_summary


STAMP = "2026-09-03T00:00:00+00:00"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "library.sqlite")
    try:
        yield database
    finally:
        database.close()


def _add_item(
    db: Database,
    item_id: str,
    day: int,
    *,
    title: str,
    source_type: str = "text_document",
    creator_id: str | None = None,
    status: str = "extracted",
    title_mode: str = "source",
) -> None:
    published_at = f"2026-09-{day:02d}T00:00:00+00:00"
    db.upsert_item(
        {
            "item_id": item_id,
            "canonical_key": item_id,
            "source_type": source_type,
            "source_url": f"https://example.test/{item_id}",
            "title": title,
            "creator_id": creator_id,
            "source_published_at": published_at,
            "source_published_at_raw": published_at,
            "source_timezone": None,
            "ingested_at": STAMP,
            "group_key": None,
            "group_title": None,
            "sequence_no": None,
            "variant_label": None,
            "source_native": {"title_mode": title_mode},
            "status": status,
            "updated_at": STAMP,
        }
    )


def _add_note(db: Database, item_id: str, **note_json: object) -> None:
    db.upsert_normalized_note(
        {
            "note_id": f"note-{item_id}",
            "item_id": item_id,
            "provider": "test",
            "model_name": "test",
            "status": "succeeded",
            "note_json": note_json,
            "generated_at": STAMP,
            "updated_at": STAMP,
            "error_text": None,
        }
    )


@pytest.fixture
def populated_db(db: Database) -> Database:
    db.upsert_creator(
        {
            "creator_id": "editor",
            "canonical_key": "editor",
            "source_type": "text_document",
            "display_name": "Editor",
            "source_url": None,
            "source_native": {},
            "created_at": STAMP,
            "updated_at": STAMP,
        }
    )
    _add_item(db, "ready", 6, title="Uploaded filename", creator_id="editor", title_mode="normalize")
    _add_note(
        db,
        "ready",
        canonical_title="  Normalized report  ",
        inferred_creator="Unselected creator",
        schema_version=3,
        doc_summary="Energy forecasts",
        organizations=["Desk"],
        series=["Outlook"],
        topic_cards=[{"title": "A"}, {"title": "B"}],
        primary_topics=["Energy"],
        source_shape="article",
        coverage_density="dense",
    )
    db.upsert_item_index_status(
        {"item_id": "ready", "status": "succeeded", "note_updated_at": STAMP, "updated_at": STAMP}
    )
    _add_item(db, "warn", 5, title="Energy outlook", creator_id="editor")
    _add_note(db, "warn", inferred_creator="Unselected creator", organizations=["Desk", "Research"])
    db.upsert_item_index_status(
        {
            "item_id": "warn",
            "status": "succeeded",
            "note_updated_at": "2026-09-02T00:00:00+00:00",
            "updated_at": STAMP,
        }
    )
    _add_item(db, "failed", 4, title="Energy data", creator_id="editor", status="failed")
    _add_item(db, "inferred", 3, title="Markets", source_type="markdown_document")
    _add_note(db, "inferred", inferred_creator="Reporter", organizations=["Newsroom"], topic_cards=[{}])
    _add_item(db, "other", 2, title="Policy")
    _add_note(db, "other", inferred_creator="Commentator")
    return db


def test_unpaged_library_keeps_legacy_summary_response(populated_db: Database) -> None:
    library = Library(populated_db)
    expected_items = [
        item_summary(
            item,
            populated_db.get_normalized_note(item["item_id"]),
            populated_db.get_item_index_status(item["item_id"]),
        )
        for item in populated_db.list_items()
    ]

    assert library.list_items() == {
        "items": expected_items,
        "creators": ["Commentator", "Editor", "Reporter"],
        "source_types": ["markdown_document", "text_document"],
    }
    assert expected_items[0]["title"] == "Normalized report"
    assert expected_items[0]["topic_card_count"] == 2
    assert expected_items[0]["health_status"] == "ok"
    assert expected_items[0]["resume_from"] is None
    assert expected_items[1]["resume_from"] == "index"
    assert expected_items[2]["resume_from"] == "extract"
    assert expected_items[1]["health_reason"] == "normalized note is newer than the local index"
    assert expected_items[3]["creator_inferred"] is True


def test_pagination_filters_health_after_counting_and_keeps_global_facets(populated_db: Database) -> None:
    response = Library(populated_db).list_items(
        page=90, page_size=1, q=" ENERGY ", source="text_document", creator="Editor", health="warn"
    )

    assert [item["item_id"] for item in response["items"]] == ["warn"]
    assert response["page"] == 1
    assert response["page_size"] == 1
    assert response["total"] == 1
    assert response["counts"] == {"all": 3, "ok": 1, "warn": 1, "error": 1}
    assert response["creators"] == ["Commentator", "Editor"]
    assert response["source_types"] == ["markdown_document", "text_document"]
    assert response["source_labels"] == {"markdown_document": "Markdown 文档", "text_document": "文本"}
    assert response["organizations"] == ["Desk", "Newsroom", "Research"]
    assert response["total_items"] == 5
    assert response["total_cards"] == 3


@pytest.mark.parametrize(
    ("query", "expected_ids"),
    [
        ("normalized report", ["ready"]),
        ("editor ready", ["ready"]),
        (" INFERRED ", ["inferred"]),
        ("markdown_document", ["inferred"]),
        ("forecasts", ["ready"]),
        ("uploaded filename", []),
    ],
)
def test_search_matches_the_summary_fields(populated_db: Database, query: str, expected_ids: list[str]) -> None:
    response = Library(populated_db).list_items(page=1, q=query)

    assert [item["item_id"] for item in response["items"]] == expected_ids
    assert response["total"] == response["counts"]["all"] == len(expected_ids)


def test_page_order_and_page_number_for_empty_results(populated_db: Database) -> None:
    library = Library(populated_db)

    last_page = library.list_items(page=90, page_size=2)
    assert last_page["page"] == 3
    assert [item["item_id"] for item in last_page["items"]] == ["other"]

    empty = library.list_items(page=90, q="no matching items")
    assert empty["page"] == 1
    assert empty["items"] == []
    assert empty["counts"] == {"all": 0, "ok": 0, "warn": 0, "error": 0}
    assert empty["total"] == 0


def test_library_cache_reuses_summary_and_refreshes_after_own_connection_writes(populated_db: Database) -> None:
    library = Library(populated_db)
    statements: list[str] = []
    populated_db.conn.set_trace_callback(statements.append)

    first = library.list_items(page=1, page_size=1)
    assert first["items"][0]["title"] == "Normalized report"
    assert any("SELECT" in statement.upper() for statement in statements)
    statements.clear()

    first["items"][0]["organizations"].clear()
    assert library.list_items(page=1, page_size=1)["items"][0]["organizations"] == ["Desk"]
    assert library.list_items(page=2, page_size=1)["items"][0]["item_id"] == "warn"
    assert all("SELECT" not in statement.upper() for statement in statements)

    populated_db.set_item_status("failed", "indexed", STAMP)
    response = library.list_items(page=1, health="ok")
    assert [item["item_id"] for item in response["items"]] == ["ready", "failed"]

    populated_db.delete_normalized_note("ready")
    response = library.list_items(page=1, page_size=1)
    assert response["items"][0]["title"] == "Uploaded filename"
    assert response["total_cards"] == 1


def test_library_cache_refreshes_after_external_commit(populated_db: Database) -> None:
    library = Library(populated_db)
    assert library.list_items(page=1)["creators"] == ["Commentator", "Editor", "Reporter"]

    with sqlite3.connect(populated_db.db_path) as external:
        external.execute("UPDATE creators SET display_name = 'New name' WHERE creator_id = 'editor'")
    external.close()

    response = library.list_items(page=1)
    assert response["creators"] == ["Commentator", "New name", "Reporter"]
    assert response["items"][0]["creator"] == "New name"


def test_library_does_not_cache_uncommitted_writes(populated_db: Database) -> None:
    library = Library(populated_db)
    populated_db.conn.execute("UPDATE creators SET display_name = 'Uncommitted' WHERE creator_id = 'editor'")
    library.list_items(page=1)
    populated_db.conn.rollback()

    assert library.list_items(page=1)["items"][0]["creator"] == "Editor"


def test_legacy_es_status_does_not_imply_a_ready_local_index(db):
    _add_item(db, "legacy", 3, title="legacy")
    _add_note(db, "legacy", schema_version=3)
    db.upsert_item_index_status({"item_id": "legacy", "backend": "elasticsearch", "status": "succeeded",
                                 "note_updated_at": STAMP, "updated_at": STAMP})
    result = Library(db).list_items(page=1)["items"][0]
    assert result["health_status"] == "warn"
    assert result["can_resume"]
