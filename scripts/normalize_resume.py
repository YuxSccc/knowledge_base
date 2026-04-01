from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "meta.sqlite"
KB_PATH = ROOT / "kb"
STOP_MARKERS = [
    "quota",
    "insufficient",
    "exhaust",
    "余额",
    "限流",
    "rate limit",
    "403 forbidden",
    "quota_exceeded",
    "billing",
    '"code":"QuotaExceeded"',
]


def load_targets(limit: int) -> list[dict[str, str]]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    failed = conn.execute(
        """
        select i.item_id, i.title, i.source_type
        from normalized_notes n
        join items i on i.item_id = n.item_id
        where n.status = 'failed'
        order by n.generated_at asc
        """
    ).fetchall()
    remaining = conn.execute(
        """
        select i.item_id, i.title, i.source_type
        from items i
        where not exists (
          select 1 from normalized_notes n
          where n.item_id = i.item_id and n.status = 'succeeded'
        )
        and not exists (
          select 1 from normalized_notes n
          where n.item_id = i.item_id and n.status = 'failed'
        )
        order by i.ingested_at asc
        """
    ).fetchall()
    conn.close()
    return ([dict(r) for r in failed] + [dict(r) for r in remaining])[:limit]


def read_usage(item_id: str) -> dict[str, int] | None:
    raw_path = ROOT / "data" / "items" / item_id / "normalized" / "raw_model_output.json"
    if not raw_path.exists():
        return None
    try:
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        payload = raw.get("response_payload") or {}
        usage = payload.get("usage")
        return usage if isinstance(usage, dict) else None
    except Exception:
        return None


def read_db_status(item_id: str) -> dict[str, str] | None:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        """
        select status, provider, model_name, error_text, generated_at
        from normalized_notes
        where item_id = ?
        """,
        (item_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def should_stop(text: str) -> bool:
    lower = text.lower()
    return any(marker.lower() in lower for marker in STOP_MARKERS)


def main() -> int:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    log_path = ROOT / f"normalize_sync_run_resume_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"
    targets = load_targets(limit)
    print(f"log={log_path.name}")
    print(f"items={len(targets)}")
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    for idx, item in enumerate(targets, start=1):
        print(f"[{idx}/{len(targets)}] normalize {item['item_id']} {item['title']}", flush=True)
        started = datetime.now().isoformat()
        proc = subprocess.run(
            [str(KB_PATH), "normalize", item["item_id"]],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
        )
        combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        usage = read_usage(item["item_id"])
        if usage:
            prompt_tokens += usage.get("prompt_tokens", 0) or 0
            completion_tokens += usage.get("completion_tokens", 0) or 0
            total_tokens += usage.get("total_tokens", 0) or 0
        result = {
            "index": idx,
            "started_at": started,
            "item_id": item["item_id"],
            "title": item["title"],
            "source_type": item["source_type"],
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "db_status": read_db_status(item["item_id"]),
            "usage": usage,
            "totals": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(result, ensure_ascii=False) + "\n")
        print(
            json.dumps(
                {
                    "item_id": item["item_id"],
                    "db_status": result["db_status"],
                    "usage": usage,
                    "totals": result["totals"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        if should_stop(combined):
            print("stop_marker_detected", flush=True)
            break
        time.sleep(1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
