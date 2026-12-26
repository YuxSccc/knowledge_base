from pathlib import Path

from fastapi.testclient import TestClient

from personal_kb.app import KnowledgeBaseApp
from personal_kb.server import create_app


def test_library_api_finds_and_reads_a_local_document_before_normalize(tmp_path: Path) -> None:
    doc = tmp_path / "sample.md"
    doc.write_text("# 观察\n\n这是一段可回查的原始材料。", encoding="utf-8")
    kb = KnowledgeBaseApp(tmp_path)
    try:
        item_id = kb.add(str(doc))[0]["item_id"]
    finally:
        kb.db.close()
    with TestClient(create_app(tmp_path)) as client:
        result = client.get("/api/kb/search", params={"scope": "source", "q": "原始材料"})
        assert result.status_code == 200
        hit, = result.json()["hits"]
        assert hit["item_id"] == item_id
        page = client.get(f"/api/kb/read/{item_id}", params={"scope": "source", "start": hit["start"]})
        assert page.json()["text"].startswith("原始材料")
        assert client.get(f"/api/kb/read/{item_id}", params={"scope": "note"}).status_code == 404
