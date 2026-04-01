from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .app import KnowledgeBaseApp
from .query_parser import SearchRequest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kb", description="Personal knowledge base CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="Ingest a supported source URL, file, or directory")
    add_parser.add_argument("target", nargs="?", help="Source URL, local file, local directory, or omit to paste a curl recipe interactively")

    batch_add_parser = subparsers.add_parser("batch-add", help="Read a text file and run kb add for each non-empty line")
    batch_add_parser.add_argument("file", help="Text file containing one source target per line")

    login_parser = subparsers.add_parser("login-bilibili", help="Run BBDown QR-code login and create/update BBDown.data")

    export_parser = subparsers.add_parser("export", help="Export ingested transcript files with readable names")
    export_parser.add_argument("target", help="Creator name, creator space URL, item ID, or supported video URL")
    export_parser.add_argument(
        "--output-dir",
        default="exports",
        help="Directory to place exported files",
    )
    export_parser.add_argument(
        "--format",
        choices=["plain", "markdown", "markdown-full", "json", "all"],
        default="plain",
        help="Export format",
    )

    list_up_parser = subparsers.add_parser("list-up", help="List all video URLs for a Bilibili creator space URL")
    list_up_parser.add_argument("space_url", help="Bilibili creator space URL")
    list_up_parser.add_argument("--output", help="Optional output txt path")

    show_parser = subparsers.add_parser("show-item", help="Show stored item metadata as JSON")
    show_parser.add_argument("item_id", help="Item ID")

    normalize_parser = subparsers.add_parser("normalize", help="Generate structured_note.json for items")
    normalize_parser.add_argument("target", nargs="?", help="Item ID, video URL, creator name, creator space URL, or omit for all items")
    normalize_parser.add_argument(
        "--batch",
        action="store_true",
        help="Submit batch-file normalize requests instead of running synchronous chat completions",
    )

    index_parser = subparsers.add_parser("index", help="Build retrieval index for items")
    index_parser.add_argument("target", nargs="?", help="Item ID, video URL, creator name, creator space URL, or omit for all items")

    delete_note_parser = subparsers.add_parser("delete-note", help="Delete normalized notes and note-derived index entries")
    delete_note_parser.add_argument("target", nargs="?", help="Item ID, video URL, creator name, creator space URL, or omit for all items")

    delete_index_parser = subparsers.add_parser("delete-index", help="Delete retrieval index entries")
    delete_index_parser.add_argument("target", nargs="?", help="Item ID, video URL, creator name, creator space URL, or omit for all items")

    delete_item_parser = subparsers.add_parser("delete-item", help="Delete item records, files, normalized notes, and index entries")
    delete_item_parser.add_argument("target", nargs="?", help="Item ID, video URL, creator name, creator space URL, local path, or omit for all items")

    search_parser = subparsers.add_parser("search", help="Search indexed retrieval units with structured filters")
    search_parser.add_argument("--creator", help="Creator display name")
    search_parser.add_argument("--from", dest="from_date", help="Inclusive published_at lower bound (ISO 8601)")
    search_parser.add_argument("--to", dest="to_date", help="Inclusive published_at upper bound (ISO 8601)")
    search_parser.add_argument("--source-type", action="append", default=[], help="Repeatable source type filter")
    search_parser.add_argument(
        "--kind",
        action="append",
        default=[],
        choices=["viewpoint", "theory", "prediction", "action", "watch", "risk", "fact", "overview"],
        help="Repeatable retrieval kind filter",
    )
    search_parser.add_argument("--keyword", action="append", default=[], help="Repeatable keyword filter")
    search_parser.add_argument("--limit", type=int, default=10, help="Maximum number of hits to return")

    ask_parser = subparsers.add_parser("ask", help="Natural-language query entrypoint")
    ask_parser.add_argument("query", help="Natural-language search query")
    ask_parser.add_argument("--limit", type=int, default=10, help="Maximum number of hits to return")

    return parser


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(filename)s:%(lineno)d %(message)s",
    )


def _read_add_target() -> str:
    if not sys.stdin.isatty():
        target = sys.stdin.read().strip()
        if target:
            return target
        raise SystemExit("kb add: expected URL or curl recipe on stdin")

    print("粘贴来源链接或 curl，结束请再输入一个空行。", file=sys.stderr)
    lines: list[str] = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line.strip() and lines:
            break
        if not line.strip() and not lines:
            continue
        lines.append(line)
    target = "\n".join(lines).strip()
    if not target:
        raise SystemExit("kb add: no input provided")
    return target


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    app = KnowledgeBaseApp(root)

    if args.command == "add":
        target = args.target or _read_add_target()
        results = app.add(target)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    if args.command == "batch-add":
        results = app.batch_add((root / args.file).resolve() if not Path(args.file).is_absolute() else Path(args.file))
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    if args.command == "login-bilibili":
        print(json.dumps(app.login_bilibili(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "export":
        exported = app.export(
            args.target,
            output_dir=(root / args.output_dir).resolve(),
            export_format=args.format,
        )
        print(json.dumps(exported, ensure_ascii=False, indent=2))
        return 0

    if args.command == "list-up":
        urls = app.list_up_videos(args.space_url)
        if args.output:
            output_path = (root / args.output).resolve()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text("\n".join(urls) + "\n", encoding="utf-8")
            print(str(output_path))
        else:
            print("\n".join(urls))
        return 0

    if args.command == "show-item":
        item = app.db.get_item(args.item_id)
        if not item:
            print(f"item not found: {args.item_id}", file=sys.stderr)
            return 1
        print(json.dumps(item, ensure_ascii=False, indent=2))
        return 0

    if args.command == "normalize":
        print(json.dumps(app.normalize(args.target, use_batch=args.batch), ensure_ascii=False, indent=2))
        return 0

    if args.command == "index":
        print(json.dumps(app.index(args.target), ensure_ascii=False, indent=2))
        return 0

    if args.command == "delete-note":
        print(json.dumps(app.delete_note(args.target), ensure_ascii=False, indent=2))
        return 0

    if args.command == "delete-index":
        print(json.dumps(app.delete_index(args.target), ensure_ascii=False, indent=2))
        return 0

    if args.command == "delete-item":
        print(json.dumps(app.delete_item(args.target), ensure_ascii=False, indent=2))
        return 0

    if args.command == "search":
        request = SearchRequest(
            creator=args.creator,
            published_at_gte=args.from_date,
            published_at_lte=args.to_date,
            source_types=list(args.source_type),
            kinds=list(args.kind),
            keywords=list(args.keyword),
            search_text=" ".join(args.keyword).strip(),
            limit=args.limit,
        )
        print(json.dumps(app.search(request), ensure_ascii=False, indent=2))
        return 0

    if args.command == "ask":
        print(json.dumps(app.ask(args.query, limit=args.limit), ensure_ascii=False, indent=2))
        return 0

    parser.error(f"unsupported command: {args.command}")
    return 2
