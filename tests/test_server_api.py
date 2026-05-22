from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient

from personal_kb.server import AddJobManager, create_app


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
