from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from personal_kb.auth import BilibiliAuthService, _read_cookie_file


class FakeBilibiliIngestor:
    def __init__(self, cookie_path: Path) -> None:
        self.cookie_path = cookie_path

    def bbdown_binary_path(self) -> Path:
        return self.cookie_path.parent / "BBDown"

    def bbdown_cookie_path(self) -> Path:
        return self.cookie_path


class FakeResponse:
    def __init__(self, payload: dict[str, Any], cookies: dict[str, str] | None = None) -> None:
        self._payload = payload
        self.cookies = cookies or {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


def test_bilibili_cookie_file_parsing(tmp_path: Path) -> None:
    cookie_path = tmp_path / "BBDown.data"
    cookie_path.write_text("DedeUserID=1; SESSDATA=abc\nbili_jct=token; blank=", encoding="utf-8")

    assert _read_cookie_file(cookie_path) == {
        "DedeUserID": "1",
        "SESSDATA": "abc",
        "bili_jct": "token",
        "blank": "",
    }


def test_bilibili_status_uses_required_cookie_keys_offline(tmp_path: Path) -> None:
    cookie_path = tmp_path / "BBDown.data"
    cookie_path.write_text(
        "DedeUserID=1;DedeUserID__ckMd5=ck;SESSDATA=session;bili_jct=csrf",
        encoding="utf-8",
    )

    status = BilibiliAuthService(FakeBilibiliIngestor(cookie_path)).status(online=False)  # type: ignore[arg-type]

    assert status["cookie_present"] is True
    assert status["required_cookie_keys_present"] is True
    assert status["logged_in"] is True
    assert status["online_checked"] is False


def test_bilibili_qr_success_writes_bbdown_cookie(monkeypatch, tmp_path: Path) -> None:
    cookie_path = tmp_path / "BBDown.data"
    service = BilibiliAuthService(FakeBilibiliIngestor(cookie_path))  # type: ignore[arg-type]
    calls: list[str] = []

    def fake_get(url: str, **_: Any) -> FakeResponse:
        calls.append(url)
        if "qrcode/poll" in url:
            return FakeResponse(
                {
                    "code": 0,
                    "data": {
                        "code": 0,
                        "url": (
                            "https://passport.bilibili.com/callback?"
                            "DedeUserID=42&DedeUserID__ckMd5=ck&SESSDATA=session%2C123&bili_jct=csrf"
                        ),
                    },
                }
            )
        return FakeResponse({"code": 0, "data": {"isLogin": True, "mid": 42, "uname": "tester"}})

    monkeypatch.setattr(httpx, "get", fake_get)

    result = service.poll_qr_session(qrcode_key="key")

    assert result["status"] == "succeeded"
    assert result["logged_in"] is True
    cookie_text = cookie_path.read_text(encoding="utf-8")
    assert "DedeUserID=42" in cookie_text
    assert "SESSDATA=session%2C123" in cookie_text
    assert any("qrcode/poll" in url for url in calls)
