from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from personal_kb.app import KnowledgeBaseApp
from personal_kb.config import Settings
from personal_kb.server import create_app


def _settings(client: TestClient) -> dict[str, dict]:
    response = client.get("/api/settings")
    assert response.status_code == 200
    return {setting["key"]: setting for setting in response.json()["settings"]}


def test_legacy_save_rejects_invalid_timeout_without_persisting(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path), raise_server_exceptions=False)
    original = _settings(client)["KB_ANSWER_TIMEOUT_SECONDS"]

    response = client.post("/api/settings", json={"key": "KB_ANSWER_TIMEOUT_SECONDS", "value": "180秒"})

    assert response.status_code == 400
    assert "KB_ANSWER_TIMEOUT_SECONDS" in response.json()["detail"]
    assert _settings(client)["KB_ANSWER_TIMEOUT_SECONDS"] == original
    assert _settings(TestClient(create_app(tmp_path)))["KB_ANSWER_TIMEOUT_SECONDS"] == original


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("KB_ANSWER_TIMEOUT_SECONDS", "180秒"),
        ("KB_LLM_TIMEOUT_SECONDS", "0"),
        ("KB_ANSWER_MAX_ITEMS", "1.5"),
        ("KB_EMBEDDING_DIMENSION", "999999"),
        ("KB_LLM_TEMPERATURE", "nan"),
        ("KB_ANSWER_TEMPERATURE", "-0.1"),
        ("KB_CODEX_WORKERS", "-1"),
        ("KB_VISUAL_MAX_FRAMES_PER_MINUTE", "0"),
        ("KB_ANSWER_BACKEND", "invalid"),
        ("KB_CODEX_REASONING_EFFORT", "invalid"),
        ("KB_ASR_DEVICE", "invalid"),
        ("KB_ASR_COMPUTE_TYPE", "invalid"),
        ("KB_LLM_BASE_URL", "https://localhost:99999/v1"),
        ("KB_LLM_API_KEY", "   "),
        ("KB_RERANK_API_KEY", ["synthetic-invalid-secret"]),
        ("KB_UNKNOWN", "value"),
    ],
)
def test_invalid_batch_keeps_every_existing_setting(tmp_path: Path, key: str, value: object) -> None:
    client = TestClient(create_app(tmp_path))
    assert client.post("/api/settings", json={"key": "KB_ANSWER_MODEL", "value": "old-model"}).is_success
    original = _settings(client)

    response = client.put(
        "/api/settings",
        json={"changes": {"KB_LLM_MODEL": "new-model", "KB_ANSWER_MODEL": None, key: value}},
    )

    assert response.status_code == 400
    assert key in response.json()["detail"]
    assert "synthetic-invalid-secret" not in response.text
    assert _settings(client) == original


def test_batch_saves_and_resets_with_one_reload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KB_ANSWER_TIMEOUT_SECONDS", "300")
    monkeypatch.setenv("KB_LLM_MODEL", "environment-model")
    monkeypatch.delenv("KB_ANSWER_MODEL", raising=False)
    monkeypatch.delenv("KB_LLM_API_KEY", raising=False)
    client = TestClient(create_app(tmp_path))
    assert client.post("/api/settings", json={"key": "KB_ANSWER_TIMEOUT_SECONDS", "value": "180"}).is_success

    reloads: list[Settings] = []
    original_reload = KnowledgeBaseApp.reload_settings

    def track_reload(app: KnowledgeBaseApp, settings: Settings | None = None) -> Settings:
        result = original_reload(app, settings)
        reloads.append(result)
        return result

    monkeypatch.setattr(KnowledgeBaseApp, "reload_settings", track_reload)
    response = client.put(
        "/api/settings",
        json={"changes": {
            "KB_LLM_MODEL": "team/provider:model-v1",
            "KB_LLM_API_KEY": "shortkey",
            "KB_CODEX_BIN": "/home/user/Custom Tools/codex",
            "KB_ANSWER_TIMEOUT_SECONDS": None,
        }},
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 3
    assert response.json()["deleted"] == 1
    assert len(reloads) == 1
    assert reloads[0].llm_model == "team/provider:model-v1"
    assert reloads[0].answer_timeout_seconds == 300

    settings = _settings(client)
    assert settings["KB_LLM_MODEL"]["source"] == "database"
    assert settings["KB_LLM_MODEL"]["updated_at"] == response.json()["updated_at"]
    assert settings["KB_ANSWER_MODEL"]["value"] == "team/provider:model-v1"
    assert settings["KB_ANSWER_TIMEOUT_SECONDS"]["value"] == "300"
    assert settings["KB_ANSWER_TIMEOUT_SECONDS"]["source"] == "environment"
    assert settings["KB_CODEX_BIN"]["value"] == "/home/user/Custom Tools/codex"
    assert settings["KB_LLM_API_KEY"]["is_secret"] is True
    assert settings["KB_LLM_API_KEY"]["has_value"] is True
    assert settings["KB_LLM_API_KEY"]["value"] == ""
    assert "shortkey" not in settings["KB_LLM_API_KEY"]["masked_value"]


def test_legacy_save_infers_secret_flag_from_catalog(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    response = client.post(
        "/api/settings", json={"key": "KB_LLM_API_KEY", "value": "secret", "is_secret": False},
    )

    assert response.status_code == 200
    assert set(response.json()) == {"key", "updated_at"}
    with sqlite3.connect(tmp_path / "data" / "meta.sqlite") as conn:
        assert conn.execute("SELECT is_secret FROM app_settings WHERE key = 'KB_LLM_API_KEY'").fetchone() == (1,)
    assert client.delete("/api/settings/KB_LLM_API_KEY").json() == {"deleted": 1}
    assert client.delete("/api/settings/KB_LLM_API_KEY").json() == {"deleted": 0}


@pytest.mark.parametrize("environment_value", ["invalid", "0"])
def test_legacy_reset_must_not_expose_an_invalid_environment_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environment_value: str,
) -> None:
    monkeypatch.setenv("KB_ANSWER_TIMEOUT_SECONDS", "180")
    client = TestClient(create_app(tmp_path), raise_server_exceptions=False)
    assert client.post("/api/settings", json={"key": "KB_ANSWER_TIMEOUT_SECONDS", "value": "90"}).is_success
    monkeypatch.setenv("KB_ANSWER_TIMEOUT_SECONDS", environment_value)

    response = client.delete("/api/settings/KB_ANSWER_TIMEOUT_SECONDS")

    assert response.status_code == 400
    assert "KB_ANSWER_TIMEOUT_SECONDS" in response.json()["detail"]
    restarted = TestClient(create_app(tmp_path))
    assert _settings(restarted)["KB_ANSWER_TIMEOUT_SECONDS"]["value"] == "90"


def test_database_write_failure_rolls_back_batch(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path), raise_server_exceptions=False)
    assert client.post("/api/settings", json={"key": "KB_ANSWER_MODEL", "value": "old-model"}).is_success
    original = _settings(client)
    with sqlite3.connect(tmp_path / "data" / "meta.sqlite") as conn:
        conn.execute("""
            CREATE TRIGGER reject_timeout BEFORE INSERT ON app_settings
            WHEN NEW.key = 'KB_ANSWER_TIMEOUT_SECONDS'
            BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END
        """)

    response = client.put(
        "/api/settings",
        json={"changes": {
            "KB_LLM_MODEL": "new-model", "KB_ANSWER_MODEL": None, "KB_ANSWER_TIMEOUT_SECONDS": "300",
        }},
    )

    assert response.status_code == 500
    assert _settings(client) == original


def test_query_parser_environment_override_is_visible_in_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KB_QUERY_PARSER_MODEL", "  custom-parser  ")
    client = TestClient(create_app(tmp_path))
    assert client.get("/api/settings").json()["query_parser_model_override"] == "custom-parser"
