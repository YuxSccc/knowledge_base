from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

import httpx

from .config import AppPaths, Settings
from .db import Database
from .documents import LocalDocumentIngestor
from .ingest_common import build_source_native, ingestion_canceled, is_ready_item_status
from .storage import sha256_file

logger = logging.getLogger(__name__)

GROUP_URL_PATTERN = re.compile(r"(?:wx\.)?zsxq\.com/group/(?P<group_id>\d+)", re.IGNORECASE)
API_BASE = "https://api.zsxq.com/v2"
DEFAULT_ZSXQ_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/146.0.0.0 Safari/537.36"
)


def is_zsxq_group_url(url: str) -> bool:
    return bool(GROUP_URL_PATTERN.search(url))


def extract_zsxq_group_id(url: str) -> str:
    match = GROUP_URL_PATTERN.search(url)
    if not match:
        raise ValueError(f"unsupported zsxq group url: {url}")
    return match.group("group_id")


def resolve_rule_for_group(group_id: str) -> ZsxqRule | None:
    for rule in RULES:
        if group_id in rule.group_ids:
            return rule
    return None


@dataclass(frozen=True)
class ZsxqCredentials:
    access_token: str
    user_agent: str
    source: str


class ZsxqRule:
    group_ids: tuple[str, ...]
    rule_name: str
    lookback_days = 180
    overlap_days = 7
    organization_name: str | None = None
    organization_aliases: tuple[str, ...] = ()

    def include_talk(self, group: dict[str, Any], topic: dict[str, Any], text: str) -> bool:
        raise NotImplementedError

    def include_file(self, group: dict[str, Any], topic: dict[str, Any], file_info: dict[str, Any]) -> bool:
        raise NotImplementedError

    def talk_title(self, group: dict[str, Any], topic: dict[str, Any], text: str) -> str:
        snippet = _single_line(text)
        if len(snippet) > 42:
            snippet = snippet[:42].rstrip() + "..."
        author_name = _extract_topic_author_name(topic) or str(group.get("name") or "知识星球")
        return f"{author_name} - {snippet}" if snippet else f"{author_name} - 长文Talk"

    def file_title(self, group: dict[str, Any], topic: dict[str, Any], file_info: dict[str, Any]) -> str:
        filename = str(file_info.get("name") or file_info.get("file_name") or "").strip()
        if filename:
            return Path(filename).stem
        return f"{str(group.get('name') or '知识星球')} 文档"

    def talk_metadata(self, group: dict[str, Any], topic: dict[str, Any], text: str) -> dict[str, Any]:
        return {
            "selection_rule": self.rule_name,
            "selection_kind": "talk",
            "text_length": len(text),
            "weighted_length": _weighted_text_length(text),
        }

    def file_metadata(self, group: dict[str, Any], topic: dict[str, Any], file_info: dict[str, Any]) -> dict[str, Any]:
        return {
            "selection_rule": self.rule_name,
            "selection_kind": "file",
        }

    def source_metadata(self, group: dict[str, Any], topic: dict[str, Any], author_name: str | None) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        if self.organization_name:
            metadata["organization_name"] = self.organization_name
        if self.organization_aliases:
            metadata["organization_aliases"] = list(dict.fromkeys(self.organization_aliases))
        author_description = _extract_topic_author_description(topic)
        if author_description:
            metadata["author_description"] = author_description
        group_owner_name = _extract_group_owner_name(group)
        if group_owner_name:
            metadata["group_owner_name"] = group_owner_name
        if author_name:
            metadata["author_name"] = author_name
        return metadata


class WeeklyWrapLongTalkRule(ZsxqRule):
    group_ids = ("51112284418814",)
    rule_name = "weekly_wrap_and_long_talks"
    organization_name = "地平线"
    organization_aliases = ("地平线",)
    weekly_wrap_pattern = re.compile(r"weekly\s*wrap", re.IGNORECASE)
    min_talk_weighted_length = 1200.0

    def include_talk(self, group: dict[str, Any], topic: dict[str, Any], text: str) -> bool:
        return _weighted_text_length(text) >= self.min_talk_weighted_length

    def include_file(self, group: dict[str, Any], topic: dict[str, Any], file_info: dict[str, Any]) -> bool:
        filename = str(file_info.get("name") or file_info.get("file_name") or "").strip()
        if not filename:
            return False
        return filename.lower().endswith(".pdf") and bool(self.weekly_wrap_pattern.search(filename))

    def talk_metadata(self, group: dict[str, Any], topic: dict[str, Any], text: str) -> dict[str, Any]:
        return {
            **super().talk_metadata(group, topic, text),
            "user_tags": ["知识星球", "长文Talk"],
        }

    def file_metadata(self, group: dict[str, Any], topic: dict[str, Any], file_info: dict[str, Any]) -> dict[str, Any]:
        return {
            **super().file_metadata(group, topic, file_info),
            "user_tags": ["知识星球", "weekly wrap", "pdf"],
        }


RULES: tuple[ZsxqRule, ...] = (
    WeeklyWrapLongTalkRule(),
)


class ZsxqClient:
    def __init__(self, credentials: ZsxqCredentials, *, timeout_seconds: int = 30) -> None:
        self.credentials = credentials
        self.client = httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=True,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://wx.zsxq.com",
                "Referer": "https://wx.zsxq.com/dweb2/",
                "User-Agent": credentials.user_agent,
            },
            cookies={"zsxq_access_token": credentials.access_token},
        )

    def close(self) -> None:
        self.client.close()

    def get_group(self, group_id: str) -> dict[str, Any]:
        groups = self.list_groups()
        for group in groups:
            if str(group.get("group_id")) == group_id:
                return group
        raise RuntimeError(f"zsxq group not visible to current account: {group_id}")

    def list_groups(self) -> list[dict[str, Any]]:
        payload = self._request_json("GET", f"{API_BASE}/groups")
        groups = payload.get("resp_data", {}).get("groups") or []
        return [group for group in groups if isinstance(group, dict)]

    def iter_topics(self, group_id: str) -> Iterable[dict[str, Any]]:
        seen_topic_ids: set[str] = set()
        end_time = ""
        while True:
            url = f"{API_BASE}/groups/{group_id}/topics?scope=all&count=20&end_time={quote(end_time)}"
            payload = self._request_json("GET", url)
            topics = payload.get("resp_data", {}).get("topics") or []
            if not topics:
                break
            yielded = 0
            for topic in topics:
                if not isinstance(topic, dict):
                    continue
                topic_id = str(topic.get("topic_id") or "")
                if not topic_id or topic_id in seen_topic_ids:
                    continue
                seen_topic_ids.add(topic_id)
                yielded += 1
                yield topic
            last_create_time = str(topics[-1].get("create_time") or "").strip()
            if not last_create_time or yielded == 0:
                break
            end_time = last_create_time

    def get_file_download_url(self, file_id: str) -> str:
        payload = self._request_json("GET", f"{API_BASE}/files/{file_id}/download_url")
        download_url = str(payload.get("resp_data", {}).get("download_url") or "").strip()
        if not download_url:
            raise RuntimeError(f"zsxq download_url missing for file_id={file_id}")
        return download_url

    def download_file(self, download_url: str, destination: Path) -> None:
        with self.client.stream("GET", download_url) as response:
            response.raise_for_status()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes():
                    if chunk:
                        handle.write(chunk)

    def _request_json(self, method: str, url: str) -> dict[str, Any]:
        last_error: str | None = None
        for attempt in range(1, 8):
            response = self.client.request(method, url)
            if response.status_code == 401:
                raise RuntimeError("zsxq access token is invalid or expired")
            response.raise_for_status()
            payload = response.json()
            if payload.get("succeeded", False):
                return payload
            code = payload.get("code")
            if code == 1059:
                last_error = f"rate-limited with code 1059 on attempt {attempt}"
                time.sleep(min(attempt, 5))
                continue
            if code == 401:
                raise RuntimeError("zsxq access token is invalid or expired")
            raise RuntimeError(f"zsxq api error code={code} payload={payload}")
        raise RuntimeError(last_error or f"zsxq api retry exhausted for {url}")


class ZsxqIngestor:
    def __init__(
        self,
        root: Path,
        paths: AppPaths,
        settings: Settings,
        db: Database,
        documents: LocalDocumentIngestor,
    ) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db
        self.documents = documents

    def add(self, url: str) -> list[dict[str, Any]]:
        if not is_zsxq_group_url(url):
            raise ValueError(f"unsupported zsxq group url: {url}")
        group_id = extract_zsxq_group_id(url)
        rule = resolve_rule_for_group(group_id)
        if rule is None:
            raise RuntimeError(f"no zsxq rule configured for group {group_id}")
        credentials = self._load_credentials()
        client = ZsxqClient(credentials)
        try:
            group = client.get_group(group_id)
            group_url = self._canonical_group_url(url)
            results: list[dict[str, Any]] = []
            sync_state = self.db.get_sync_state("zsxq_group", group_id)
            cutoff_dt = self._sync_cutoff(sync_state, rule)
            oldest_seen_dt: datetime | None = None
            scanned_topics = 0
            for topic in client.iter_topics(group_id):
                if ingestion_canceled():
                    return results
                scanned_topics += 1
                topic_dt = _parse_topic_datetime(topic.get("create_time"))
                if oldest_seen_dt is None or topic_dt < oldest_seen_dt:
                    oldest_seen_dt = topic_dt
                if topic_dt < cutoff_dt:
                    logger.info(
                        "zsxq sync reached cutoff group_id=%s cutoff=%s topic_time=%s scanned=%s",
                        group_id,
                        cutoff_dt.isoformat(),
                        topic_dt.isoformat(),
                        scanned_topics,
                    )
                    break
                results.extend(self._ingest_topic_matches(client, group, group_url, topic, rule))
                if ingestion_canceled():
                    # A partial scan must not advance the successful sync cursor.
                    return results
            self.db.upsert_sync_state(
                {
                    "source_type": "zsxq_group",
                    "source_key": group_id,
                    "source_url": group_url,
                    "rule_name": rule.rule_name,
                    "last_synced_at": datetime.now().astimezone().isoformat(),
                    "last_successful_cursor": oldest_seen_dt.isoformat() if oldest_seen_dt else None,
                    "lookback_days": rule.lookback_days,
                    "overlap_days": rule.overlap_days,
                    "state_json": {
                        "scanned_topics": scanned_topics,
                        "matched_count": len(results),
                        "credentials_source": credentials.source,
                    },
                    "updated_at": datetime.now().astimezone().isoformat(),
                }
            )
            return results
        finally:
            client.close()

    def delete_sync_state(self, url: str) -> int:
        if not is_zsxq_group_url(url):
            return 0
        return self.db.delete_sync_state("zsxq_group", extract_zsxq_group_id(url))

    def _sync_cutoff(self, sync_state: dict[str, Any] | None, rule: ZsxqRule) -> datetime:
        now = datetime.now().astimezone()
        if sync_state and sync_state.get("last_synced_at"):
            try:
                last_synced = datetime.fromisoformat(str(sync_state["last_synced_at"])).astimezone()
                return last_synced - timedelta(days=rule.overlap_days)
            except ValueError:
                pass
        return now - timedelta(days=rule.lookback_days)

    def _ingest_topic_matches(
        self,
        client: ZsxqClient,
        group: dict[str, Any],
        group_url: str,
        topic: dict[str, Any],
        rule: ZsxqRule,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        topic_id = str(topic.get("topic_id") or "")
        if not topic_id:
            return results
        author_name = _extract_topic_author_name(topic)
        published_dt = _parse_topic_datetime(topic.get("create_time"))
        published_at_iso = published_dt.isoformat()
        published_at_raw = str(topic.get("create_time") or published_at_iso)
        source_timezone = published_dt.isoformat()[-6:]
        group_id = str(group.get("group_id") or "")
        group_name = str(group.get("name") or group_id)
        topic_source_url = f"{group_url}#topic-{topic_id}"
        text = _extract_topic_text(topic)
        if text and rule.include_talk(group, topic, text):
            existing = self.db.get_zsxq_item_by_topic_id(topic_id)
            if existing and is_ready_item_status(existing.get("status")):
                results.append(
                    {
                        "item_id": existing["item_id"],
                        "title": existing["title"],
                        "status": "skipped",
                        "reason": "already_ingested",
                        "source_url": existing["source_url"],
                        "group_key": existing["group_key"],
                    }
                )
            else:
                talk_title = rule.talk_title(group, topic, text)
                rule_meta = rule.source_metadata(group, topic, author_name)
                talk_native = build_source_native(
                    "zsxq",
                    author_name=str(rule_meta.get("author_name") or "").strip() or author_name,
                    organization_name=str(rule_meta.get("organization_name") or "").strip() or None,
                    organization_aliases=rule_meta.get("organization_aliases") or [],
                    extra={
                        "group_id": group_id,
                        "group_name": group_name,
                        "group_url": group_url,
                        "topic_id": topic_id,
                        "topic_type": str(topic.get("type") or ""),
                        **rule_meta,
                        **rule.talk_metadata(group, topic, text),
                    },
                )
                results.extend(
                    self.documents.add_remote_text(
                        source_type="zsxq_talk",
                        canonical_key=f"zsxq:topic:{topic_id}",
                        source_url=topic_source_url,
                        title=talk_title,
                        creator_name=author_name,
                        published_at_iso=published_at_iso,
                        published_at_raw=published_at_raw,
                        source_timezone=source_timezone,
                        source_native=talk_native,
                        text=text,
                        group_key=f"zsxq:group:{group_id}",
                        group_title=group_name,
                        raw_filename=f"topic_{topic_id}.txt",
                    )
                )

        for file_info in _extract_topic_files(topic):
            if ingestion_canceled():
                break
            file_id = str(file_info.get("file_id") or "")
            if not file_id or not rule.include_file(group, topic, file_info):
                continue
            existing = self.db.get_zsxq_item_by_file_id(file_id)
            if existing and is_ready_item_status(existing.get("status")):
                results.append(
                    {
                        "item_id": existing["item_id"],
                        "title": existing["title"],
                        "status": "skipped",
                        "reason": "already_ingested",
                        "source_url": existing["source_url"],
                        "group_key": existing["group_key"],
                    }
                )
                continue
            filename = str(file_info.get("name") or file_info.get("file_name") or f"{file_id}.pdf").strip()
            suffix = Path(filename).suffix.lower() or ".pdf"
            with tempfile.TemporaryDirectory() as temp_root:
                temp_path = Path(temp_root) / f"download{suffix}"
                download_url = client.get_file_download_url(file_id)
                client.download_file(download_url, temp_path)
                file_hash = sha256_file(temp_path)
                duplicate = self.db.get_item_by_asset_sha256(file_hash, asset_types=["raw_document"])
                if duplicate and is_ready_item_status(duplicate.get("status")):
                    results.append(
                        {
                            "item_id": duplicate["item_id"],
                            "title": duplicate["title"],
                            "status": "skipped",
                            "reason": "duplicate_content_sha256",
                            "source_url": duplicate["source_url"],
                            "group_key": duplicate["group_key"],
                        }
                    )
                    continue
                file_title = rule.file_title(group, topic, file_info)
                rule_meta = rule.source_metadata(group, topic, author_name)
                file_native = build_source_native(
                    "zsxq",
                    author_name=str(rule_meta.get("author_name") or "").strip() or author_name,
                    organization_name=str(rule_meta.get("organization_name") or "").strip() or None,
                    organization_aliases=rule_meta.get("organization_aliases") or [],
                    extra={
                        "group_id": group_id,
                        "group_name": group_name,
                        "group_url": group_url,
                        "topic_id": topic_id,
                        "file_id": file_id,
                        "file_name": filename,
                        "sha256": file_hash,
                        **rule_meta,
                        **rule.file_metadata(group, topic, file_info),
                    },
                )
                results.extend(
                    self.documents.add_remote_pdf(
                        temp_path,
                        source_type="zsxq_pdf_document",
                        canonical_key=f"local_document:sha256:{file_hash}",
                        source_url=f"{topic_source_url}#file-{file_id}",
                        title=file_title,
                        creator_name=author_name,
                        published_at_iso=published_at_iso,
                        published_at_raw=published_at_raw,
                        source_timezone=source_timezone,
                        source_native=file_native,
                        group_key=f"zsxq:group:{group_id}",
                        group_title=group_name,
                        raw_filename=f"source{suffix}",
                    )
                )
        return results

    def _load_credentials(self) -> ZsxqCredentials:
        if self.settings.zsxq_access_token:
            return ZsxqCredentials(
                access_token=self.settings.zsxq_access_token,
                user_agent=self.settings.zsxq_user_agent or DEFAULT_ZSXQ_USER_AGENT,
                source="env",
            )
        credentials_path = self.root / ".zsxq_credentials.json"
        if credentials_path.exists():
            payload = json.loads(credentials_path.read_text(encoding="utf-8"))
            access_token = str(
                payload.get("access_token")
                or payload.get("zsxq_access_token")
                or ""
            ).strip()
            user_agent = str(
                payload.get("user_agent")
                or payload.get("zsxq_user_agent")
                or ""
            ).strip()
            if access_token:
                return ZsxqCredentials(
                    access_token=access_token,
                    user_agent=user_agent or DEFAULT_ZSXQ_USER_AGENT,
                    source=str(credentials_path),
                )
        raise RuntimeError(
            "missing zsxq credentials; set KB_ZSXQ_ACCESS_TOKEN or create .zsxq_credentials.json with access_token"
        )

    def _canonical_group_url(self, url: str) -> str:
        return f"https://wx.zsxq.com/group/{extract_zsxq_group_id(url)}"


def _extract_topic_text(topic: dict[str, Any]) -> str:
    talk = topic.get("talk")
    if not isinstance(talk, dict):
        return ""
    return _clean_topic_text(str(talk.get("text") or ""))


def _extract_topic_files(topic: dict[str, Any]) -> list[dict[str, Any]]:
    talk = topic.get("talk")
    if not isinstance(talk, dict):
        return []
    files = talk.get("files") or []
    return [file_info for file_info in files if isinstance(file_info, dict)]


def _extract_topic_author_name(topic: dict[str, Any]) -> str | None:
    candidates = [
        _nested_get(topic, "talk", "owner", "name"),
        _nested_get(topic, "talk", "owner", "nickname"),
        _nested_get(topic, "talk", "owner", "display_name"),
        _nested_get(topic, "owner", "name"),
        _nested_get(topic, "owner", "nickname"),
        _nested_get(topic, "user", "name"),
        _nested_get(topic, "user", "nickname"),
        _nested_get(topic, "author", "name"),
        _nested_get(topic, "author", "nickname"),
    ]
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    return None


def _extract_topic_author_description(topic: dict[str, Any]) -> str | None:
    candidates = [
        _nested_get(topic, "talk", "owner", "description"),
        _nested_get(topic, "owner", "description"),
        _nested_get(topic, "user", "description"),
        _nested_get(topic, "author", "description"),
    ]
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    return None


def _extract_group_owner_name(group: dict[str, Any]) -> str | None:
    candidates = [
        _nested_get(group, "owner", "name"),
        _nested_get(group, "owner", "nickname"),
    ]
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    return None


def _nested_get(payload: dict[str, Any], *keys: str) -> Any:
    current: Any = payload
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _parse_topic_datetime(value: Any) -> datetime:
    text = str(value or "").strip()
    if not text:
        return datetime.now().astimezone()
    normalized = text
    if re.match(r".*[+\-]\d{4}$", normalized):
        normalized = f"{normalized[:-2]}:{normalized[-2:]}"
    try:
        return datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return datetime.now().astimezone()


def _single_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _clean_topic_text(text: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", text)
    without_entities = re.sub(r"&[a-zA-Z0-9#]+;", " ", without_tags)
    return _single_line(without_entities)


def _weighted_text_length(text: str) -> float:
    total = 0.0
    for char in text:
        if _is_cjk(char):
            total += 1.0
        elif char.isascii() and char.isalnum():
            total += 0.5
    return total


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
    )
