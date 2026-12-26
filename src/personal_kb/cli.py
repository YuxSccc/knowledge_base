from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .app import KnowledgeBaseApp
from .config import NORMALIZE_MODES
from .reader import add_reader_commands, run_reader

LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kb", description="Personal knowledge base CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="Ingest a supported source URL, file, or directory")
    add_parser.add_argument("target", nargs="?", help="Source URL, local file, local directory, or omit to paste a curl recipe interactively")

    batch_add_parser = subparsers.add_parser("batch-add", help="Read a text file and run kb add for each non-empty line")
    batch_add_parser.add_argument("file", help="Text file containing one source target per line")

    subparsers.add_parser("login-bilibili", help="Run BBDown QR-code login and create/update BBDown.data")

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

    extract_parser = subparsers.add_parser("extract", help="Rebuild extracted artifacts from existing raw assets")
    extract_parser.add_argument("target", nargs="?", help="Item ID, URL, creator name, or omit for all items")
    extract_parser.add_argument("--force", action="store_true", help="Delete existing extracted artifacts and rebuild them")
    extract_parser.add_argument("--no-visual", action="store_true", help="Skip local video frame/OCR artifact preparation")

    normalize_parser = subparsers.add_parser("normalize", help="Generate structured_note.json for items")
    normalize_parser.add_argument("--mode", choices=NORMALIZE_MODES, help="Choose how to edit unfinished items")
    normalize_parser.add_argument("target", nargs="?", help="Item ID, video URL, creator name, creator space URL, or omit for all items")
    normalize_parser.add_argument(
        "--batch",
        action="store_true",
        help="Submit batch-file normalize requests instead of running synchronous chat completions",
    )
    normalize_parser.add_argument(
        "--collect-only",
        action="store_true",
        help="Only collect completed normalize batch results; do not submit new stage requests",
    )

    classify_series_parser = subparsers.add_parser("classify-series", help="Classify normalized items into stable series metadata")
    classify_series_parser.add_argument("target", nargs="?", help="Item ID, URL, creator name, or omit for all items")

    subparsers.add_parser("migrate-search", help="Copy verified vectors from the old ES index into a new search.sqlite")

    index_parser = subparsers.add_parser("index", help="Index normalized topic cards in search.sqlite")
    index_parser.add_argument("target", nargs="?", help="Item ID, URL, creator name, or omit for all items")
    index_parser.add_argument("--recreate", action="store_true", help="Delete and recreate the local index before indexing")
    index_parser.add_argument(
        "--batch",
        action="store_true",
        help="Submit embedding requests with the OpenAI-compatible Batch File API before writing local documents",
    )
    index_parser.add_argument(
        "--collect-only",
        action="store_true",
        help="Only collect completed index embedding batch results; do not submit new requests",
    )

    index_delete_parser = subparsers.add_parser("index-delete", help="Delete locally indexed topic cards")
    _add_delete_scope(index_delete_parser, "Delete the entire local index")

    retrieve_parser = subparsers.add_parser("retrieve", help="Parse a natural-language query and retrieve topic cards from the local index")
    retrieve_parser.add_argument("query", help="Natural-language query")
    retrieve_parser.add_argument("--limit", type=int, help="Maximum number of grouped items to return")

    ask_parser = subparsers.add_parser("ask", help="Retrieve evidence and synthesize a grounded answer")
    ask_parser.add_argument("query", help="Natural-language query")
    ask_parser.add_argument("--limit", type=int, help="Maximum number of grouped items to use")

    web_parser = subparsers.add_parser("web", help="Run the local web console")
    web_parser.add_argument("--host", default="127.0.0.1", help="Host to bind")
    web_parser.add_argument("--port", type=int, default=8000, help="Port to bind")
    web_parser.add_argument("--reload", action="store_true", help="Enable uvicorn reload")

    delete_note_parser = subparsers.add_parser("delete-note", help="Delete normalized notes")
    _add_delete_scope(delete_note_parser, "Delete notes for all items")

    delete_item_parser = subparsers.add_parser("delete-item", help="Delete item records, files, and normalized notes")
    _add_delete_scope(delete_item_parser, "Delete all items and their files")

    add_reader_commands(subparsers.add_parser("reader", help="Read and export text via the local KB web service"))
    return parser


def _add_delete_scope(parser: argparse.ArgumentParser, all_help: str) -> None:
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("target", nargs="?", help="Item ID, source URL, creator, or local path")
    scope.add_argument("--all", action="store_true", help=all_help)
    parser.add_argument("--multiple", action="store_true", help="Allow a specific target to match multiple items")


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


def _warn_if_index_unavailable(app: KnowledgeBaseApp) -> None:
    health = app.check_index_connection()
    if health.get("ok"):
        return
    LOGGER.warning(
        "Local search index unavailable (%s). Run ./kb migrate-search or ./kb index if needed.",
        health.get("error_text"),
    )


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "reader":
        return run_reader(args, parser)
    delete_commands = {"delete-note": "delete_note", "delete-item": "delete_item", "index-delete": "index_delete"}
    if args.command in delete_commands and args.multiple and args.all:
        parser.error("--multiple requires a specific target and cannot be combined with --all")
    root = Path(__file__).resolve().parents[2]
    app = KnowledgeBaseApp(root)

    if args.command in delete_commands:
        operation = getattr(app, delete_commands[args.command])
        try:
            result = operation(args.target, delete_all=args.all, allow_multiple=args.multiple)
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("errors") else 0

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

    if args.command == "extract":
        print(
            json.dumps(
                app.extract(args.target, force=args.force, visual=not args.no_visual),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "normalize":
        results = app.normalize(args.target, use_batch=args.batch, collect_only=args.collect_only, normalize_mode=args.mode)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    if args.command == "classify-series":
        print(json.dumps(app.classify_series(args.target), ensure_ascii=False, indent=2))
        return 0

    if args.command == "migrate-search":
        from .retrieval.migrate import migrate_search

        print(json.dumps(migrate_search(paths=app.paths, settings=app.settings, db=app.db), indent=2))
        return 0

    if args.command == "index":
        print(
            json.dumps(
                app.index(args.target, recreate=args.recreate, use_batch=args.batch, collect_only=args.collect_only),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "retrieve":
        print(json.dumps(app.retrieve(args.query, limit=args.limit), ensure_ascii=False, indent=2))
        return 0

    if args.command == "ask":
        print(json.dumps(app.ask(args.query, limit=args.limit), ensure_ascii=False, indent=2))
        return 0

    if args.command == "web":
        import uvicorn

        _warn_if_index_unavailable(app)
        uvicorn.run(
            "personal_kb.server:create_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=args.reload,
        )
        return 0

    parser.error(f"unsupported command: {args.command}")
    return 2
