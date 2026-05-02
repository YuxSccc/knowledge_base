#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.app import KnowledgeBaseApp
from personal_kb.storage import item_paths, sha256_file, stable_id, write_json
from personal_kb.utils import run_command, tmpdir, utc_now_iso


logger = logging.getLogger("backfill_bilibili_raw_video")

VIDEO_EXTENSIONS = (".mp4", ".m4s", ".flv", ".mkv", ".webm", ".avi", ".mov")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Backfill Bilibili raw video assets without touching existing raw_audio "
            "or extracted transcripts."
        )
    )
    parser.add_argument("targets", nargs="*", help="Optional item_id(s). Defaults to all Bilibili items.")
    parser.add_argument("--limit", type=int, default=None, help="Process at most N items.")
    parser.add_argument("--force", action="store_true", help="Re-download even when a raw_video asset exists.")
    parser.add_argument("--dry-run", action="store_true", help="Only print planned work.")
    parser.add_argument(
        "--muxed",
        action="store_true",
        help="Download muxed video+audio instead of video-only. Default is video-only to avoid duplicating audio.",
    )
    parser.add_argument(
        "--dfn-priority",
        default="",
        help='Optional BBDown quality priority, e.g. "1080P 高清, 720P 高清".',
    )
    parser.add_argument(
        "--encoding-priority",
        default="avc,hevc,av1",
        help="BBDown video codec priority. Default avoids Dolby Vision/HEVC-first paths that may require mp4box.",
    )
    parser.add_argument("--log-file", default="", help="Optional log file path.")
    return parser.parse_args()


def configure_logging(log_file: str) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def list_bilibili_items(app: KnowledgeBaseApp, targets: list[str]) -> list[dict[str, Any]]:
    if targets:
        items: list[dict[str, Any]] = []
        for target in targets:
            item = app.db.get_item(target)
            if item is None:
                raise SystemExit(f"unknown item_id: {target}")
            if item.get("source_type") != "bilibili_video":
                raise SystemExit(f"not a bilibili_video item: {target}")
            items.append(item)
        return items

    rows = app.db.conn.execute(
        """
        SELECT * FROM items
        WHERE source_type = 'bilibili_video'
        ORDER BY source_published_at DESC, item_id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def existing_raw_video(app: KnowledgeBaseApp, item_id: str) -> Path | None:
    for asset in app.db.get_assets(item_id, "raw_video"):
        path = app.root / str(asset["rel_path"])
        if path.exists():
            return path
    raw_dir = item_paths(app.paths, item_id).raw_dir
    for path in sorted(raw_dir.glob("video.*")):
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
            return path
    return None


def find_downloaded_video(temp_dir: Path) -> Path | None:
    candidates: list[Path] = []
    for extension in VIDEO_EXTENSIONS:
        candidates.extend(temp_dir.rglob(f"*{extension}"))
    candidates = [path for path in candidates if path.is_file() and path.stat().st_size > 0]
    if not candidates:
        return None
    candidates.sort(key=lambda path: path.stat().st_size, reverse=True)
    return candidates[0]


def item_page(item: dict[str, Any]) -> int:
    try:
        value = int(item.get("sequence_no") or 1)
    except (TypeError, ValueError):
        value = 1
    return max(1, value)


def register_existing_video(app: KnowledgeBaseApp, item: dict[str, Any], path: Path) -> None:
    app.bilibili.media.register_asset(
        str(item["item_id"]),
        "raw_video",
        path,
        {
            "kind": "video",
            "source": "bilibili_backfill_existing_file",
        },
    )


def download_one(
    app: KnowledgeBaseApp,
    item: dict[str, Any],
    *,
    muxed: bool,
    dfn_priority: str,
    encoding_priority: str,
) -> dict[str, Any]:
    item_id = str(item["item_id"])
    page = item_page(item)
    source_url = str(item.get("source_url") or "").strip()
    if not source_url:
        raise RuntimeError(f"missing source_url for {item_id}")

    run_id = stable_id("run", f"{item_id}:download_raw_video:{utc_now_iso()}")
    app.db.create_run(
        {
            "run_id": run_id,
            "item_id": item_id,
            "stage": "download_raw_video",
            "tool_name": "BBDown",
            "tool_version": None,
                "tool_config_json": {
                    "page": page,
                    "video_only": not muxed,
                    "dfn_priority": dfn_priority,
                    "encoding_priority": encoding_priority,
                },
            "status": "running",
            "started_at": utc_now_iso(),
            "finished_at": None,
            "error_text": None,
        }
    )
    try:
        with tmpdir() as temp_root:
            temp_dir = Path(temp_root)
            args = [
                str(app.bilibili._bbdown_binary()),
                "--skip-cover",
                "--skip-subtitle",
                "--work-dir",
                str(temp_dir),
                "--ffmpeg-path",
                app.settings.ffmpeg_path,
                "-F",
                item_id,
                "-M",
                item_id,
                "-p",
                str(page),
            ]
            if not muxed:
                args.append("--video-only")
            if dfn_priority:
                args.extend(["--dfn-priority", dfn_priority])
            if encoding_priority:
                args.extend(["--encoding-priority", encoding_priority])
            args.append(source_url)

            completed = run_command(args, cwd=app.root)
            downloaded = find_downloaded_video(temp_dir)
            if downloaded is None:
                produced = sorted(str(path.relative_to(temp_dir)) for path in temp_dir.rglob("*") if path.is_file())
                raise RuntimeError(f"BBDown did not produce a video file under {temp_dir}; files={produced}")

            raw_dir = item_paths(app.paths, item_id).raw_dir
            raw_dir.mkdir(parents=True, exist_ok=True)
            destination = raw_dir / f"video{downloaded.suffix.lower()}"
            if destination.exists():
                destination = raw_dir / f"video_{sha256_file(downloaded)[:12]}{downloaded.suffix.lower()}"
            shutil.move(str(downloaded), str(destination))

        metadata_path = item_paths(app.paths, item_id).raw_dir / "video_backfill_metadata.json"
        write_json(
            metadata_path,
            {
                "item_id": item_id,
                "source_url": source_url,
                "page": page,
                "downloaded_at": utc_now_iso(),
                "video_only": not muxed,
                "path": str(destination.relative_to(app.root)),
                "bbdown_stdout_tail": completed.stdout[-4000:],
                "bbdown_stderr_tail": completed.stderr[-4000:],
            },
        )
        app.bilibili.media.register_asset(
            item_id,
            "raw_video",
            destination,
            {
                "kind": "video",
                "source": "bilibili_backfill",
                "video_only": not muxed,
                "page": page,
            },
        )
        app.bilibili.media.register_asset(
            item_id,
            "raw_video_metadata",
            metadata_path,
            {"kind": "metadata", "source": "bilibili_backfill"},
        )
        app.db.finish_run(run_id, "succeeded", utc_now_iso())
        return {
            "item_id": item_id,
            "status": "downloaded",
            "path": str(destination.relative_to(app.root)),
            "size_bytes": destination.stat().st_size,
        }
    except Exception as exc:
        app.db.finish_run(run_id, "failed", utc_now_iso(), str(exc))
        raise


def main() -> int:
    args = parse_args()
    configure_logging(args.log_file)
    app = KnowledgeBaseApp(ROOT)
    app.db.conn.execute("PRAGMA busy_timeout = 30000")

    items = list_bilibili_items(app, args.targets)
    if args.limit is not None:
        items = items[: max(0, args.limit)]

    planned: list[dict[str, Any]] = []
    for item in items:
        item_id = str(item["item_id"])
        existing = existing_raw_video(app, item_id)
        if existing is not None and not args.force:
            # If a file exists but the asset row is missing, register it without downloading.
            if not app.db.get_assets(item_id, "raw_video"):
                register_existing_video(app, item, existing)
                planned.append({"item_id": item_id, "status": "registered_existing", "path": str(existing.relative_to(app.root))})
            else:
                planned.append({"item_id": item_id, "status": "skipped", "reason": "raw_video_exists", "path": str(existing.relative_to(app.root))})
            continue
        planned.append({"item_id": item_id, "status": "pending", "title": item.get("title"), "page": item_page(item)})

    to_download = [entry for entry in planned if entry["status"] == "pending"]
    logger.info("bilibili raw video backfill plan: total=%s to_download=%s dry_run=%s", len(planned), len(to_download), args.dry_run)
    if args.dry_run:
        print(json.dumps({"total": len(planned), "to_download": len(to_download), "items": planned[:50]}, ensure_ascii=False, indent=2))
        return 0

    results: list[dict[str, Any]] = []
    for index, entry in enumerate(to_download, start=1):
        item = app.db.get_item(str(entry["item_id"]))
        if item is None:
            continue
        logger.info("downloading raw video %s/%s item_id=%s title=%s", index, len(to_download), item["item_id"], item["title"])
        try:
            result = download_one(
                app,
                item,
                muxed=args.muxed,
                dfn_priority=args.dfn_priority,
                encoding_priority=args.encoding_priority,
            )
            logger.info("downloaded raw video item_id=%s path=%s", result["item_id"], result["path"])
            results.append(result)
        except Exception as exc:  # noqa: BLE001
            logger.exception("raw video backfill failed item_id=%s", item["item_id"])
            results.append({"item_id": item["item_id"], "status": "failed", "error": str(exc)})

    summary = {
        "planned": len(planned),
        "download_attempts": len(to_download),
        "downloaded": sum(1 for item in results if item["status"] == "downloaded"),
        "failed": sum(1 for item in results if item["status"] == "failed"),
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
