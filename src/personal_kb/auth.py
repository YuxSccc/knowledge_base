from __future__ import annotations

import base64
import io
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus, urlparse

import httpx

from .bilibili import BilibiliIngestor
from .zsxq import ZsxqClient, ZsxqIngestor

BILIBILI_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_QR_GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
BILIBILI_QR_POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
REQUIRED_BILIBILI_COOKIE_KEYS = ("DedeUserID", "DedeUserID__ckMd5", "SESSDATA", "bili_jct")


@dataclass(frozen=True)
class BilibiliQrSession:
    login_id: str
    qrcode_key: str
    qrcode_url: str
    created_at: float
    expires_at: float


class BilibiliAuthService:
    def __init__(self, ingestor: BilibiliIngestor) -> None:
        self.ingestor = ingestor

    def status(self, *, online: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "tool_available": False,
            "bbdown_path": None,
            "cookie_file": None,
            "cookie_present": False,
            "required_cookie_keys_present": False,
            "online_checked": False,
            "logged_in": False,
        }
        try:
            binary = self.ingestor.bbdown_binary_path()
            cookie_file = self.ingestor.bbdown_cookie_path()
            result.update({"tool_available": binary.exists(), "bbdown_path": str(binary), "cookie_file": str(cookie_file)})
        except Exception as exc:
            result["error"] = str(exc)
            return result

        cookies = _read_cookie_file(cookie_file)
        result["cookie_present"] = bool(cookies)
        result["required_cookie_keys_present"] = all(key in cookies for key in REQUIRED_BILIBILI_COOKIE_KEYS)
        expires_at = _cookie_expires_at(cookies)
        if expires_at:
            result["expires_at"] = expires_at

        if not online or not result["required_cookie_keys_present"]:
            result["logged_in"] = bool(result["required_cookie_keys_present"])
            return result

        result["online_checked"] = True
        try:
            response = httpx.get(
                BILIBILI_NAV_URL,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com"},
                cookies=cookies,
                timeout=15,
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") or {}
            result["logged_in"] = bool(payload.get("code") == 0 and data.get("isLogin"))
            result["mid"] = str(data.get("mid") or cookies.get("DedeUserID") or "")
            result["uname"] = str(data.get("uname") or "")
            result["vip_type"] = data.get("vipType")
        except Exception as exc:
            result["logged_in"] = False
            result["error"] = str(exc)
        return result

    def generate_qr_session(self, *, login_id: str, ttl_seconds: int = 180) -> tuple[BilibiliQrSession, dict[str, Any]]:
        response = httpx.get(
            BILIBILI_QR_GENERATE_URL,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com"},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"bilibili qr generate failed: {payload}")
        data = payload.get("data") or {}
        qrcode_url = str(data.get("url") or "")
        qrcode_key = str(data.get("qrcode_key") or "")
        if not qrcode_url or not qrcode_key:
            raise RuntimeError(f"bilibili qr generate missing url/key: {payload}")
        now = time.time()
        session = BilibiliQrSession(
            login_id=login_id,
            qrcode_key=qrcode_key,
            qrcode_url=qrcode_url,
            created_at=now,
            expires_at=now + ttl_seconds,
        )
        return session, _qr_session_payload(session)

    def poll_qr_session(self, *, qrcode_key: str) -> dict[str, Any]:
        response = httpx.get(
            BILIBILI_QR_POLL_URL,
            params={"qrcode_key": qrcode_key},
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com"},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"bilibili qr poll failed: {payload}")
        data = payload.get("data") or {}
        code = int(data.get("code") or 0)
        status = {
            0: "succeeded",
            86038: "expired",
            86090: "waiting_confirm",
            86101: "waiting_scan",
        }.get(code, "unknown")
        result = {"status": status, "code": code, "message": data.get("message") or ""}
        if code == 0:
            cookies = _cookies_from_qr_success(response=response, callback_url=str(data.get("url") or ""))
            if not all(key in cookies for key in REQUIRED_BILIBILI_COOKIE_KEYS):
                raise RuntimeError("bilibili qr login succeeded but required cookies were missing")
            cookie_file = self.ingestor.bbdown_cookie_path()
            _write_cookie_file(cookie_file, cookies)
            result["cookie_file"] = str(cookie_file)
            result["logged_in"] = self.status(online=True).get("logged_in", False)
        return result


class ZsxqAuthService:
    def __init__(self, ingestor: ZsxqIngestor) -> None:
        self.ingestor = ingestor

    def status(self, *, group_id: str | None = None) -> dict[str, Any]:
        try:
            credentials = self.ingestor._load_credentials()
        except Exception as exc:
            return {
                "configured": False,
                "valid": False,
                "online_checked": False,
                "visible_group": False,
                "error": str(exc),
            }
        client = ZsxqClient(credentials)
        try:
            groups = client.list_groups()
            visible_group = None
            target_group = str(group_id or "").strip() or None
            if target_group:
                visible_group = any(str(group.get("group_id") or "") == target_group for group in groups)
            return {
                "configured": True,
                "source": credentials.source,
                "valid": True,
                "online_checked": True,
                "groups_count": len(groups),
                "group_id": target_group,
                "visible_group": visible_group,
            }
        except Exception as exc:
            return {
                "configured": True,
                "source": credentials.source,
                "valid": False,
                "online_checked": True,
                "visible_group": False,
                "group_id": group_id,
                "error": str(exc),
            }
        finally:
            client.close()


def _qr_session_payload(session: BilibiliQrSession) -> dict[str, Any]:
    return {
        "login_id": session.login_id,
        "qrcode_url": session.qrcode_url,
        "qrcode_data_url": _qr_data_url(session.qrcode_url),
        "created_at": datetime.fromtimestamp(session.created_at, tz=timezone.utc).isoformat(),
        "expires_at": datetime.fromtimestamp(session.expires_at, tz=timezone.utc).isoformat(),
    }


def _read_cookie_file(path: Path) -> dict[str, str]:
    if not path.exists() or not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    cookies: dict[str, str] = {}
    for part in text.replace("\n", ";").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key:
            cookies[key] = value
    return cookies


def _write_cookie_file(path: Path, cookies: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    written: set[str] = set()
    ordered: list[str] = []
    for key in ("DedeUserID", "DedeUserID__ckMd5", "Expires", "SESSDATA", "bili_jct", "gourl", "first_domain"):
        if cookies.get(key):
            ordered.append(f"{key}={cookies[key]}")
            written.add(key)
    for key, value in cookies.items():
        if key not in written:
            ordered.append(f"{key}={value}")
    path.write_text(";".join(ordered), encoding="utf-8")


def _cookie_expires_at(cookies: dict[str, str]) -> str | None:
    expires = cookies.get("Expires")
    if not expires:
        sessdata = cookies.get("SESSDATA") or ""
        parts = sessdata.split("%2C")
        if len(parts) > 1 and parts[1].isdigit():
            expires = parts[1]
    if not expires or not str(expires).isdigit():
        return None
    return datetime.fromtimestamp(int(expires), tz=timezone.utc).isoformat()


def _cookies_from_qr_success(*, response: httpx.Response, callback_url: str) -> dict[str, str]:
    cookies = {key: value for key, value in response.cookies.items()}
    parsed = urlparse(callback_url)
    for part in parsed.query.split("&"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = unquote_plus(key).strip()
        if key:
            cookies[key] = value
    cookies.setdefault("gourl", "https%3A%2F%2Fwww.bilibili.com")
    cookies.setdefault("first_domain", ".bilibili.com")
    return cookies


def _qr_data_url(value: str) -> str:
    try:
        import qrcode
    except Exception:
        return ""
    image = qrcode.make(value)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"
