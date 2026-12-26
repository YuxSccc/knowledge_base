from __future__ import annotations

import importlib.util
from pathlib import Path
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from personal_kb import server
from personal_kb.app import KnowledgeBaseApp, UrlRoute
from personal_kb.server import AddJobManager, create_app


def test_importing_server_does_not_open_or_migrate_the_default_database() -> None:
    spec = importlib.util.spec_from_file_location(server.__name__, server.__file__)
    assert spec and spec.loader
    isolated = importlib.util.module_from_spec(spec)
    with patch("personal_kb.app.KnowledgeBaseApp") as kb:
        spec.loader.exec_module(isolated)
        kb.assert_not_called()
        assert isolated.app is isolated.app
        kb.assert_called_once()


def test_unknown_api_route_does_not_return_spa_html(tmp_path: Path) -> None:
    static_dir = tmp_path / "web" / "dist"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")

    client = TestClient(create_app(tmp_path))
    response = client.get("/api/not-a-real-route")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert "API route not found" in response.text


def test_add_job_waiting_for_lock_is_pending_and_cancelable() -> None:
    class FakeKb:
        def add(self, target: str) -> list[dict[str, str]]:
            raise AssertionError(f"canceled job should not run add: {target}")

    manager = AddJobManager(FakeKb())  # type: ignore[arg-type]
    manager._execution_lock.acquire()  # noqa: SLF001 - keeps the worker in pending state.
    try:
        job = manager.create(
            targets=["https://example.com/video"],
            metadata_by_target={},
            normalize=True,
            classify_series=True,
            index=True,
        )
        for _ in range(50):
            current = manager.get(job["job_id"])
            if current and current["status"] == "pending":
                break
            time.sleep(0.02)
        current = manager.get(job["job_id"])
        assert current is not None
        assert current["status"] == "pending"

        canceled = manager.cancel(job["job_id"])
        assert canceled is not None
        assert canceled["status"] == "canceled"
        assert canceled["finished_at"]
    finally:
        manager._execution_lock.release()  # noqa: SLF001


def test_collection_url_is_dispatched_before_the_creator_space_route(tmp_path: Path) -> None:
    kb = KnowledgeBaseApp(tmp_path)
    collection_url = "https://space.bilibili.com/3461580035459135/lists/1861028?type=season"
    calls: list[str] = []
    kb._url_routes = [
        UrlRoute(
            "bilibili_collection",
            kb._is_bilibili_collection_url,
            lambda url: calls.append(url) or [{"status": "collection"}],
        ),
        UrlRoute(
            "bilibili_space",
            kb._is_bilibili_space_url,
            lambda url: (_ for _ in ()).throw(AssertionError("must not import the full creator space")),
        ),
    ]

    assert kb.add_url(collection_url) == [{"status": "collection"}]
    assert calls == [collection_url]


def test_add_file_upload_creates_add_job_target(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))

    response = client.post(
        "/api/add-files",
        files=[("files", ("note.txt", b"hello", "text/plain"))],
        data={
            "metadata_json": '{"author_name":"Analyst","organization_name":"Desk","title_mode":"normalize"}',
            "normalize": "false",
            "classify_series": "false",
            "index": "false",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["targets"]
    uploaded = Path(payload["targets"][0])
    assert uploaded.exists()
    assert uploaded.name == "note.txt"
    assert uploaded.read_text(encoding="utf-8") == "hello"
    metadata = payload["metadata_by_target"][str(uploaded)]
    assert metadata["author_name"] == "Analyst"
    assert metadata["organization_name"] == "Desk"
    assert metadata["title_mode"] == "normalize"
    assert metadata["published_at_raw"].startswith("web_upload:")


def test_batch_upload_preserves_distinct_contents_with_colliding_filenames(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    files = [("conflict+1.txt", "alpha"), ("conflict=1.txt", "beta"), ("conflict=1.txt", "gamma")]
    response = client.post(
        "/api/add-files",
        files=[("files", (name, body.encode(), "text/plain")) for name, body in files],
        data={
            "metadata_json": '{"author_name":"Analyst","organization_name":"Desk","title_mode":"filename"}',
            "normalize": "false",
            "classify_series": "false",
            "index": "false",
        },
    )
    assert response.status_code == 200
    for _ in range(150):
        job = client.get("/api/add-jobs/" + response.json()["job_id"]).json()
        if job["finished_at"]:
            break
        time.sleep(0.02)
    assert job["status"] == "succeeded", job["errors"]
    assert len(set(job["targets"])) == len(files)
    items = {item["source_url"]: item for item in client.get("/api/items").json()["items"]}
    for target, (_, body) in zip(job["targets"], files, strict=True):
        assert Path(target).name == "conflict_1.txt"
        assert Path(target).read_text(encoding="utf-8") == body
        assert job["metadata_by_target"][target]["organization_name"] == "Desk"
        assert items[target]["creator"] == "Analyst"
        result = client.get("/api/kb/search", params={"scope": "source", "q": body}).json()
        assert [hit["item_id"] for hit in result["hits"]] == [items[target]["item_id"]]


def test_add_file_upload_accepts_supported_local_video(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))

    response = client.post(
        "/api/add-files",
        files=[("files", ("recording.mp4", b"video-bytes", "video/mp4"))],
        data={
            "metadata_json": '{"author_name":"Analyst","title_mode":"filename"}',
            "normalize": "false",
            "classify_series": "false",
            "index": "false",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    uploaded = Path(payload["targets"][0])
    assert uploaded.name == "recording.mp4"
    assert uploaded.read_bytes() == b"video-bytes"


def test_add_job_extracts_before_normalize() -> None:
    class FakeKb:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def add(self, target: str) -> list[dict[str, str]]:
            self.calls.append(("add", target))
            return [{"item_id": "item_a"}]

        def extract(self, target: str) -> list[dict[str, str]]:
            self.calls.append(("extract", target))
            return [{"item_id": target, "status": "transcribed"}]

        def normalize(self, target: str) -> list[dict[str, str]]:
            self.calls.append(("normalize", target))
            return [{"item_id": target, "status": "normalized"}]

        def classify_series(self, target: str) -> list[dict[str, str]]:
            self.calls.append(("classify_series", target))
            return [{"item_id": target, "status": "classified"}]

        def index(self, target: str) -> list[dict[str, str]]:
            self.calls.append(("index", target))
            return [{"item_id": target, "status": "indexed"}]

    kb = FakeKb()
    manager = AddJobManager(kb)  # type: ignore[arg-type]
    job = manager.create(
        targets=["https://example.com/video"],
        metadata_by_target={},
        normalize=True,
        classify_series=True,
        index=True,
    )
    for _ in range(100):
        current = manager.get(job["job_id"])
        if current and current["status"] in {"succeeded", "completed_with_errors", "failed"}:
            break
        time.sleep(0.02)

    assert kb.calls == [
        ("add", "https://example.com/video"),
        ("extract", "item_a"),
        ("normalize", "item_a"),
        ("classify_series", "item_a"),
        ("index", "item_a"),
    ]


def test_library_paging_is_opt_in_and_validated(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    assert client.get("/api/items").json() == {"items": [], "creators": [], "source_types": []}
    result = client.get("/api/items", params={"page": 3, "page_size": 20, "health": "warn"}).json()
    assert result["page"] == 1
    assert result["page_size"] == 20
    assert result["total"] == result["total_items"] == result["total_cards"] == 0
    assert result["counts"] == {"all": 0, "ok": 0, "warn": 0, "error": 0}
    for params in ({"page": 0}, {"page_size": 10001}, {"health": "bogus"}):
        assert client.get("/api/items", params=params).status_code == 422


def test_add_insights_saves_mode_for_every_file_and_rejects_unknown_mode(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    assert client.get("/api/add-jobs").json()["normalize_modes"] == ["research", "insights"]
    assert client.post("/api/add-jobs", json={"targets": ["x"], "normalize_mode": "typo"}).status_code == 422
    assert client.post("/api/normalize", json={"target": "x", "normalize_mode": "typo"}).status_code == 422
    response = client.post("/api/add-files", files=[
        ("files", ("first.txt", b"first text", "text/plain")),
        ("files", ("second.txt", b"second text", "text/plain")),
    ], data={"normalize_mode": "insights", "normalize": "false", "classify_series": "false", "index": "false"})
    assert response.status_code == 200
    for _ in range(150):
        job = client.get("/api/add-jobs/" + response.json()["job_id"]).json()
        if job["status"] == "succeeded":
            break
        time.sleep(0.02)
    assert job["status"] == "succeeded", job["errors"]
    kb = KnowledgeBaseApp(tmp_path)
    try:
        assert [item["normalize_mode"] for item in kb.db.list_items()] == ["insights", "insights"]
    finally:
        kb.db.close()
