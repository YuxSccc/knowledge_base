import shutil
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from personal_kb import cli
from personal_kb.app import KnowledgeBaseApp
from personal_kb.bilibili import PageInfo, VideoInspection
from personal_kb.server import create_app
from personal_kb.storage import item_paths


COMMANDS = [("delete-item", "delete_item"), ("delete-note", "delete_note"), ("index-delete", "index_delete")]


@pytest.mark.parametrize(("command", "method"), COMMANDS)
def test_cli_requires_exactly_one_delete_scope(command, method, monkeypatch):
    app = Mock()
    factory = Mock(return_value=app)
    monkeypatch.setattr(cli, "KnowledgeBaseApp", factory)
    for arguments in ([], ["item_one", "--all"], ["--all", "--multiple"]):
        with pytest.raises(SystemExit) as error:
            cli.main([command, *arguments])
        assert error.value.code == 2
    factory.assert_not_called()

    operation = getattr(app, method)
    operation.return_value = {}
    assert cli.main([command, "item_one"]) == 0
    operation.assert_called_with("item_one", delete_all=False, allow_multiple=False)
    assert cli.main([command, "--all"]) == 0
    operation.assert_called_with(None, delete_all=True, allow_multiple=False)
    assert cli.main([command, "Author", "--multiple"]) == 0
    operation.assert_called_with("Author", delete_all=False, allow_multiple=True)


@pytest.mark.parametrize(("command", "method"), COMMANDS)
def test_application_rejects_ambiguous_delete_before_resolving_items(command, method, tmp_path):
    app = KnowledgeBaseApp(tmp_path)
    app._resolve_items = Mock(side_effect=AssertionError("unscoped deletion"))
    app.index_service.delete_items = Mock()
    operation = getattr(app, method)
    with pytest.raises(ValueError, match="target"):
        operation()
    with pytest.raises(ValueError, match="target"):
        operation(" ")
    with pytest.raises(ValueError, match="target"):
        operation("item_one", delete_all=True)
    app.index_service.delete_items.assert_not_called()


@pytest.fixture
def two_documents(tmp_path):
    kb = KnowledgeBaseApp(tmp_path)
    ids = []
    try:
        for i in range(2):
            path = tmp_path / f"document-{i}.txt"
            path.write_text(f"Distinct text {i}", encoding="utf-8")
            ids.append(kb.add_local_document(str(path), author_name="SampleWriter")[0]["item_id"])
        yield kb, ids
    finally:
        kb.db.close()


@pytest.mark.parametrize("suffix", ["", "/note"])
def test_single_item_routes_never_interpret_author_or_path_as_id(two_documents, suffix):
    kb, ids = two_documents
    with TestClient(create_app(kb.root)) as client:
        for value in ("SampleWriter", "missing", "document-0.txt"):
            assert client.delete(f"/api/items/{value}{suffix}").status_code == 404
        assert {item["item_id"] for item in kb.db.list_items()} == set(ids)
        # An ID may also name a directory. API deletion must never walk it.
        (kb.root / ids[0]).mkdir()
        response = client.delete(f"/api/items/{ids[0]}{suffix}")
        assert response.status_code == 200
        result = response.json()
        assert (result["notes"] if suffix else result)["item_ids"] == [ids[0]]
        assert kb.db.get_item(ids[1])


@pytest.mark.parametrize(("command", "method"), COMMANDS)
def test_multi_target_delete_requires_opt_in(two_documents, command, method):
    kb, ids = two_documents
    operation = getattr(kb, method)
    with pytest.raises(ValueError, match="--multiple"):
        operation("SampleWriter")
    assert {item["item_id"] for item in kb.db.list_items()} == set(ids)
    result = operation("SampleWriter", allow_multiple=True)
    assert set(result.get("notes", result)["item_ids"]) == set(ids)


@pytest.fixture
def bili_parts(tmp_path, monkeypatch):
    kb = KnowledgeBaseApp(tmp_path)
    url = "https://www.bilibili.com/video/BV1abcDEF123"
    pages = [PageInfo(i, str(100 + i), f"Part {i}", 600) for i in (1, 2)]
    inspection = VideoInspection(url, "BV1abcDEF123", "123", "Course", "2026-05-01",
                                 "2026-05-01T00:00:00+08:00", "+08:00", None, None, None, None, pages, "")
    monkeypatch.setattr(kb.bilibili, "preflight_access", lambda _: None)
    monkeypatch.setattr(kb.bilibili, "inspect", lambda _: inspection)
    monkeypatch.setattr(kb.bilibili, "_ensure_video_downloaded", Mock(side_effect=RuntimeError("offline")))
    try:
        ids = [row["item_id"] for row in kb.add(url)]
        assert len(set(ids)) == 2
        yield kb, url, ids
    finally:
        kb.db.close()


@pytest.mark.parametrize(("command", "method"), COMMANDS)
def test_delete_url_with_explicit_part_never_expands_to_other_parts(bili_parts, command, method):
    kb, url, ids = bili_parts
    result = getattr(kb, method)(f"{url}?from=feed&p=2")
    assert result.get("notes", result)["item_ids"] == [ids[1]]
    assert kb.db.get_item(ids[0])


def test_invalid_part_never_becomes_a_batch_delete(bili_parts):
    kb, url, ids = bili_parts
    for query in ("p=", "p=0", "p=1&p=2", "p=x"):
        with pytest.raises(ValueError, match="part"):
            kb.delete_item(f"{url}?{query}", allow_multiple=True)
    assert kb.delete_item(f"{url}?p=3", allow_multiple=True)["count"] == 0
    assert {item["item_id"] for item in kb.db.list_items()} == set(ids)


def test_failed_web_delete_reports_file_error_and_can_retry(two_documents):
    kb, ids = two_documents
    path = item_paths(kb.paths, ids[0]).item_dir
    with TestClient(create_app(kb.root)) as client:
        with patch("personal_kb.item_cleanup.shutil.rmtree", side_effect=PermissionError("read-only disk")):
            response = client.delete(f"/api/items/{ids[0]}")
        assert response.status_code == 500
        assert "read-only disk" in response.json()["detail"]
        assert path.exists() and kb.db.get_item(ids[0])
        assert client.delete(f"/api/items/{ids[0]}").json()["removed_dirs"] == [str(path)]
        assert not path.exists() and not kb.db.get_item(ids[0])


def test_cli_exits_nonzero_when_item_files_cannot_be_removed(two_documents, monkeypatch):
    kb, ids = two_documents
    monkeypatch.setattr(cli, "KnowledgeBaseApp", lambda _: kb)
    with patch("personal_kb.item_cleanup.shutil.rmtree", side_effect=PermissionError("locked file")):
        assert cli.main(["delete-item", ids[0]]) == 1
    assert kb.db.get_item(ids[0])


def test_partial_directory_removal_keeps_failed_row_and_reports_only_successes(two_documents):
    kb, ids = two_documents
    failed, succeeded = [item_paths(kb.paths, item_id) for item_id in ids]
    remove = shutil.rmtree

    def partial_failure(path, **kwargs):
        if path == failed.item_dir:
            remove(failed.extracted_dir)
            if not kwargs.get("ignore_errors"):
                raise PermissionError("locked original")
        else:
            remove(path, **kwargs)

    with patch("personal_kb.item_cleanup.shutil.rmtree", side_effect=partial_failure):
        result = kb.delete_item("SampleWriter", allow_multiple=True)
    assert result["status"] == "partial"
    assert result["errors"][0]["item_id"] == ids[0]
    assert result["item_ids"] == [ids[1]]
    assert result["removed_dirs"] == [str(succeeded.item_dir)]
    assert result["count"] == 1
    assert kb.db.get_item(ids[0]) and not kb.db.get_item(ids[1])
    assert failed.raw_dir.exists() and not failed.extracted_dir.exists()
    assert kb.delete_item(ids[0])["count"] == 1


def test_missing_item_directory_allows_metadata_cleanup(two_documents):
    kb, ids = two_documents
    shutil.rmtree(item_paths(kb.paths, ids[0]).item_dir)
    result = kb.delete_item(ids[0])
    assert result["count"] == 1
    assert result["removed_dirs"] == []
