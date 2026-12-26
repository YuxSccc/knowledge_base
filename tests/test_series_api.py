from pathlib import Path

from fastapi.testclient import TestClient

from personal_kb.server import create_app


def test_create_series_conflict_keeps_existing_definition(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    original = {"series_id": "weekly", "name": "Weekly", "creators": ["Author"], "enabled": False}
    assert client.post("/api/series", json=original).status_code == 200
    before = client.get("/api/series").json()
    conflict = client.post("/api/series", json={"series_id": " weekly ", "name": "New"})
    assert conflict.status_code == 409
    assert "weekly" in conflict.json()["detail"]
    assert client.get("/api/series").json() == before


def test_edit_series_only_updates_the_selected_existing_id(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    for key in ("a", "b"):
        assert client.post("/api/series", json={"series_id": key, "name": key}).status_code == 200
    before = client.get("/api/series").json()
    assert client.put("/api/series/a", json={"series_id": "b", "name": "Changed"}).status_code == 400
    assert client.put("/api/series/c", json={"series_id": "c", "name": "Stale"}).status_code == 404
    assert client.get("/api/series").json() == before

    edited = {"series_id": "a", "name": "Updated", "creators": ["New"], "source_types": ["pdf_document"]}
    assert client.put("/api/series/a", json=edited).status_code == 200
    definitions = {row["id"]: row for row in client.get("/api/series").json()["series"]}
    assert definitions["a"]["name"] == "Updated"
    assert definitions["a"]["creators"] == ["New"]
    assert definitions["a"]["source_types"] == ["pdf_document"]
    assert definitions["b"]["name"] == "b"
