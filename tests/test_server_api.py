from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from personal_kb.server import create_app


def test_unknown_api_route_does_not_return_spa_html(tmp_path: Path) -> None:
    static_dir = tmp_path / "web" / "dist"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")

    client = TestClient(create_app(tmp_path))
    response = client.get("/api/not-a-real-route")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert "API route not found" in response.text
