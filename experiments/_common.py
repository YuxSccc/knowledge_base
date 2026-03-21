from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
import sys
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from personal_kb.config import AppPaths
from personal_kb.utils import format_hms

logger = logging.getLogger("experiments")
APP_PATHS = AppPaths.from_root(ROOT)


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(filename)s:%(lineno)d %(message)s",
    )


@dataclass
class CorpusUnit:
    unit_id: str
    item_id: str
    unit_type: str
    title: str
    creator: str
    source_type: str
    source_url: str
    published_at: str
    published_at_ts: int
    text: str
    start_ms: int | None = None
    end_ms: int | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "unit_id": self.unit_id,
            "item_id": self.item_id,
            "unit_type": self.unit_type,
            "title": self.title,
            "creator": self.creator,
            "source_type": self.source_type,
            "source_url": self.source_url,
            "published_at": self.published_at,
            "published_at_ts": self.published_at_ts,
        }
        if self.start_ms is not None:
            payload["start_ms"] = self.start_ms
        if self.end_ms is not None:
            payload["end_ms"] = self.end_ms
            payload["time_range"] = f"{format_hms(self.start_ms / 1000)} - {format_hms(self.end_ms / 1000)}"
        return payload

    def excerpt(self, max_length: int = 140) -> str:
        cleaned = re.sub(r"\s+", " ", self.text).strip()
        if len(cleaned) <= max_length:
            return cleaned
        return cleaned[: max_length - 1] + "…"


@dataclass
class ParsedQuery:
    raw_query: str
    filters: dict[str, Any]
    search_text: str
    preferred_unit_types: list[str]
    fallback_unit_types: list[str]
    parser_confidence: str
    debug: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_output_dir(script_name: str) -> Path:
    return APP_PATHS.tool_cache_dir / "experiments" / script_name


def resolve_output_dir(output_dir: str | Path) -> Path:
    path = Path(output_dir)
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def print_brief(title: str, lines: Iterable[str]) -> None:
    print(f"\n== {title} ==")
    for line in lines:
        print(line)


def safe_main(
    script_name: str,
    output_dir: str | Path,
    main_fn,
    *,
    auto_install: bool = False,
    install_requirements_file: str | Path | None = None,
    install_packages: list[str] | None = None,
) -> None:
    attempted_auto_install = False
    while True:
        try:
            main_fn()
            return
        except Exception as exc:  # noqa: BLE001
            if auto_install and not attempted_auto_install and _should_auto_install(exc):
                attempted_auto_install = True
                try:
                    _auto_install_dependencies(
                        install_requirements_file=install_requirements_file,
                        install_packages=install_packages,
                    )
                    continue
                except Exception as install_exc:  # noqa: BLE001
                    exc = RuntimeError(f"{exc}; auto-install failed: {install_exc}")
            _write_error(script_name, output_dir, exc)
            return


def _write_error(script_name: str, output_dir: str | Path, exc: Exception) -> None:
        resolved_output = resolve_output_dir(output_dir)
        error_payload = {
            "script": script_name,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }
        write_json(resolved_output / "error.json", error_payload)
        write_text(
            resolved_output / "ERROR.md",
            (
                f"# {script_name}\n\n"
                f"脚本运行失败：`{exc}`\n\n"
                "## 常见原因\n"
                "- 缺少可选依赖\n"
                "- 首次运行需要下载模型\n"
                "- 小模型接口地址或 API Key 没有配置\n\n"
                "## 建议\n"
                "- 先执行 `pip install -r requirements-experiments.txt`\n"
                "- 再回到脚本顶部的 `USER CONFIG` 检查模型名、地址和 query 配置\n"
            ),
        )
        print_brief(script_name, [f"failed: {exc}", f"details: {resolved_output / 'ERROR.md'}"])


def _should_auto_install(exc: Exception) -> bool:
    if isinstance(exc, ModuleNotFoundError):
        return True
    message = str(exc)
    return any(
        hint in message
        for hint in [
            "missing optional dependency",
            "does not recognize this architecture",
            "requires bitsandbytes",
        ]
    )


def _auto_install_dependencies(
    *,
    install_requirements_file: str | Path | None = None,
    install_packages: list[str] | None = None,
) -> None:
    command = [sys.executable, "-m", "pip", "install"]
    if install_requirements_file:
        requirements_path = Path(install_requirements_file)
        if not requirements_path.is_absolute():
            requirements_path = ROOT / requirements_path
        command.extend(["-r", str(requirements_path)])
    if install_packages:
        command.extend(install_packages)
    if len(command) <= 4:
        raise RuntimeError("no install target configured for auto-install")
    print_brief("auto-install", [f"running: {' '.join(command)}"])
    subprocess.run(command, check=True)


def parse_iso_datetime(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def to_unix_ts(value: str | datetime) -> int:
    dt = parse_iso_datetime(value) if isinstance(value, str) else value
    return int(dt.timestamp())


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(APP_PATHS.meta_db))
    conn.row_factory = sqlite3.Row
    return conn


def list_creators() -> list[dict[str, Any]]:
    conn = get_db_connection()
    rows = conn.execute(
        """
        SELECT creator_id, display_name, source_url, source_type
        FROM creators
        ORDER BY display_name COLLATE NOCASE
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def list_items(
    *,
    target_creators: list[str] | None = None,
    target_items: list[str] | None = None,
) -> list[dict[str, Any]]:
    conn = get_db_connection()
    rows = conn.execute(
        """
        SELECT
            items.item_id,
            items.title,
            items.source_type,
            items.source_url,
            items.source_published_at,
            creators.display_name AS creator_name
        FROM items
        LEFT JOIN creators ON creators.creator_id = items.creator_id
        ORDER BY items.source_published_at DESC, items.title ASC
        """
    ).fetchall()
    conn.close()
    result = [dict(row) for row in rows]
    if target_creators:
        allowed = set(target_creators)
        result = [row for row in result if row.get("creator_name") in allowed]
    if target_items:
        allowed_items = set(target_items)
        result = [row for row in result if row["item_id"] in allowed_items]
    return result


def load_transcript_segments(item_id: str) -> list[dict[str, Any]]:
    conn = get_db_connection()
    rows = conn.execute(
        """
        SELECT segment_index, start_ms, end_ms, text, language
        FROM transcript_segments
        WHERE item_id = ?
        ORDER BY segment_index ASC
        """,
        (item_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def load_item_map(
    *,
    target_creators: list[str] | None = None,
    target_items: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    return {item["item_id"]: item for item in list_items(target_creators=target_creators, target_items=target_items)}


def build_corpus_units(
    *,
    target_creators: list[str] | None = None,
    target_items: list[str] | None = None,
    chunk_target_chars: int = 700,
    chunk_overlap_chars: int = 140,
    include_item_overview: bool = True,
) -> list[CorpusUnit]:
    items = list_items(target_creators=target_creators, target_items=target_items)
    units: list[CorpusUnit] = []
    for item in items:
        creator = item.get("creator_name") or "unknown"
        published_at = item["source_published_at"]
        published_at_ts = to_unix_ts(published_at)
        segments = load_transcript_segments(item["item_id"])
        if include_item_overview:
            overview_text = (
                f"标题: {item['title']}\n"
                f"作者: {creator}\n"
                f"发布时间: {published_at}\n"
                f"来源: {item['source_url']}"
            )
            units.append(
                CorpusUnit(
                    unit_id=f"{item['item_id']}:overview",
                    item_id=item["item_id"],
                    unit_type="item_overview",
                    title=item["title"],
                    creator=creator,
                    source_type=item["source_type"],
                    source_url=item["source_url"],
                    published_at=published_at,
                    published_at_ts=published_at_ts,
                    text=overview_text,
                )
            )
        if not segments:
            continue
        current: list[dict[str, Any]] = []
        current_chars = 0
        chunk_index = 0
        for segment in segments:
            current.append(segment)
            current_chars += len(segment["text"])
            if current_chars >= chunk_target_chars:
                units.append(_make_chunk_unit(item, creator, published_at, published_at_ts, current, chunk_index))
                chunk_index += 1
                current = _carry_overlap(current, chunk_overlap_chars)
                current_chars = sum(len(seg["text"]) for seg in current)
        if current:
            units.append(_make_chunk_unit(item, creator, published_at, published_at_ts, current, chunk_index))
    return units


def _carry_overlap(segments: list[dict[str, Any]], overlap_chars: int) -> list[dict[str, Any]]:
    if overlap_chars <= 0 or not segments:
        return []
    kept: list[dict[str, Any]] = []
    count = 0
    for segment in reversed(segments):
        kept.append(segment)
        count += len(segment["text"])
        if count >= overlap_chars:
            break
    kept.reverse()
    return kept


def _make_chunk_unit(
    item: dict[str, Any],
    creator: str,
    published_at: str,
    published_at_ts: int,
    segments: list[dict[str, Any]],
    chunk_index: int,
) -> CorpusUnit:
    start_ms = segments[0]["start_ms"]
    end_ms = segments[-1]["end_ms"]
    body = "\n".join(segment["text"].strip() for segment in segments if segment["text"].strip())
    text = (
        f"标题: {item['title']}\n"
        f"作者: {creator}\n"
        f"发布时间: {published_at}\n"
        f"片段时间: {format_hms(start_ms / 1000)} - {format_hms(end_ms / 1000)}\n"
        f"正文:\n{body}"
    )
    return CorpusUnit(
        unit_id=f"{item['item_id']}:chunk:{chunk_index:03d}",
        item_id=item["item_id"],
        unit_type="transcript_chunk",
        title=item["title"],
        creator=creator,
        source_type=item["source_type"],
        source_url=item["source_url"],
        published_at=published_at,
        published_at_ts=published_at_ts,
        text=text,
        start_ms=start_ms,
        end_ms=end_ms,
    )


def lexical_terms(text: str) -> list[str]:
    normalized = text.lower()
    ascii_terms = re.findall(r"[a-z0-9_]+", normalized)
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{1,}", text)
    tokens: list[str] = []
    seen: set[str] = set()
    for term in ascii_terms:
        if term not in seen:
            tokens.append(term)
            seen.add(term)
    for run in cjk_runs:
        candidates: list[str] = []
        if len(run) <= 4:
            candidates.append(run)
        if len(run) == 1:
            candidates.append(run)
        else:
            for idx in range(len(run) - 1):
                candidates.append(run[idx : idx + 2])
        for term in candidates:
            if term not in seen:
                tokens.append(term)
                seen.add(term)
    return tokens


def lexical_tokenize(text: str) -> str:
    return " ".join(lexical_terms(text))


def hits_to_markdown(hits: list[dict[str, Any]], *, title: str) -> str:
    lines = [f"# {title}", ""]
    for idx, hit in enumerate(hits, start=1):
        lines.append(f"## {idx}. {hit.get('title', 'untitled')}")
        lines.append(f"- Creator: {hit.get('creator', 'unknown')}")
        lines.append(f"- Published At: {hit.get('published_at', 'unknown')}")
        lines.append(f"- Unit Type: {hit.get('unit_type', 'unknown')}")
        if "score" in hit:
            lines.append(f"- Score: {hit['score']}")
        if hit.get("time_range"):
            lines.append(f"- Time Range: {hit['time_range']}")
        lines.append(f"- Text: {hit.get('text', '').strip()}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def corpus_hit_from_unit(unit: CorpusUnit, *, score: float | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = unit.to_payload()
    payload["text"] = unit.excerpt(220)
    if score is not None:
        payload["score"] = round(float(score), 6)
    if extra:
        payload.update(extra)
    return payload
