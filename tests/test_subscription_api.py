from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from personal_kb.server import create_app


def test_fresh_bilibili_presets_are_opt_in_and_disappear_when_removed(tmp_path: Path) -> None:
    with patch("personal_kb.bilibili.BilibiliIngestor._fetch_json_api") as fetch:
        with TestClient(create_app(tmp_path)) as client:
            for url in ["https://example.org", "https://space.bilibili.com/123"]:
                row = client.post("/api/add-presets", json={"label": "example", "target": url}).json()
            result = client.get("/api/subscriptions")
            assert result.status_code == 200
            sub, = result.json()["subscriptions"]
            assert sub["preset_id"] == row["preset_id"] and not sub["enabled"] and not sub["pending"]
            client.delete("/api/add-presets/" + row["preset_id"]).raise_for_status()
            assert client.get("/api/subscriptions").json()["subscriptions"] == []
        fetch.assert_not_called()
