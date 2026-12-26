#!/usr/bin/env python3
"""Read a local KB through its text API without opening the repository or database."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Reader:
    def __init__(self) -> None:
        origin = os.environ.get("KB_READER_URL") or "http://127.0.0.1:" + os.environ.get("KB_WEB_PORT", "8000")
        self.base = origin.rstrip("/")
        url = urlsplit(self.base)
        if (
            url.scheme not in ("http", "https")
            or url.hostname not in ("127.0.0.1", "localhost", "::1", "kb.localhost")
            or url.path
            or url.query
            or url.fragment
            or url.username is not None
            or url.password is not None
        ):
            raise ValueError("KB_READER_URL must be a local KB origin, e.g. http://127.0.0.1:8000")
        self.http = build_opener(ProxyHandler({}), _NoRedirect())

    def _get(self, endpoint: str, **params: Any) -> dict[str, Any]:
        query = urlencode({k: v for k, v in params.items() if v is not None})
        with self.http.open(f"{self.base}/api/kb/{endpoint}?{query}", timeout=120) as response:
            if response.headers.get_content_type() != "application/json":
                raise ValueError("Expected the KB text API. Check KB_READER_URL and the running KB version.")
            return json.load(response)

    def _link(self, hit: dict[str, Any], position: int | None = None) -> str:
        scope = hit["scope"]
        if scope == "meta":
            scope = "note" if hit.get("has_note", True) else "source"
            position = 0
        params = {
            "item": hit["item_id"],
            "scope": scope,
            "start": hit["start"] if position is None else position,
        }
        return f"{self.base}/#library?{urlencode(params)}"

    def search(self, **filters: Any) -> dict[str, Any]:
        results = self._get("search", **filters)
        for hit in results["hits"]:
            hit["url"] = self._link(hit)
        return results

    def read(self, item_id: str, scope: str, start: int, limit: int, around: int | None = None) -> dict[str, Any]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", item_id):
            raise ValueError("Invalid item ID")
        if around is not None:
            start = max(0, around - limit // 2)
        page = self._get(f"read/{item_id}", scope=scope, start=start, limit=limit)
        page["url"] = self._link(page, around)
        return page

    def by_creator(self, creator: str, *, creator_match: str = "exact") -> Iterator[str]:
        offset = 0
        while True:
            page = self.search(scope="meta", creator=creator, creator_match=creator_match, offset=offset, limit=200)
            for hit in page["hits"]:
                # Older servers ignore creator_match. Verify all pages before writing any files.
                name = hit["creator"]
                matches = name == creator if creator_match == "exact" else creator.casefold() in name.casefold()
                if not matches:
                    raise ValueError("Unexpected creator in search results. Check the server version before exporting.")
                yield hit["item_id"]
            offset += len(page["hits"])
            if not page["hits"] or offset >= page["total"]:
                break

    def export_note(self, item_id: str, directory: Path) -> Path:
        page = self.read(item_id, "note", 0, 64000)
        pieces = [page["text"]]
        first = page
        while page["next_start"] is not None:
            if page["next_start"] <= page["start"]:
                raise ValueError("Invalid text pagination")
            page = self.read(item_id, "note", page["next_start"], 64000)
            if page["total"] != first["total"]:
                raise ValueError("Note changed during export. Try again.")
            pieces.append(page["text"])
        slug = re.sub(r"[^\w.-]+", "_", first["title"]).strip("._")[:54] or "note"
        target = directory / f"{slug}--{item_id}.md"
        metadata = " · ".join(filter(None, [first["creator"], first["published_at"][:10], item_id]))
        with target.open("x", encoding="utf-8") as stream:
            stream.write(f"[{first['title']}]({first['url']}) · {metadata}\n\n")
            stream.writelines(pieces)
        return target


def _add_creator_filter(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--creator", help="Creator display name, as shown in Library")
    parser.add_argument(
        "--creator-match", choices=("exact", "contains"), default="exact",
        help="Match the full name (default) or a case-insensitive substring",
    )


def add_reader_commands(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="reader_action", required=True)
    search = commands.add_parser("search", help="Search local KB text without calling any model")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--scope", choices=("meta", "note", "source", "all"), default="note")
    _add_creator_filter(search)
    search.add_argument("--source", help="Exact source type, e.g. bilibili_video")
    search.add_argument("--after", help="Inclusive publication date YYYY-MM-DD (Asia/Shanghai)")
    search.add_argument("--before", help="Inclusive publication date YYYY-MM-DD (Asia/Shanghai)")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--offset", type=int, default=0)
    for command, label in [("read", "a normalized note"), ("source", "the extracted source text")]:
        read = commands.add_parser(command, help=f"Read {label} from the local KB")
        read.add_argument("item_id")
        pos = read.add_mutually_exclusive_group()
        pos.add_argument("--start", type=int, default=0, help="Zero-based character offset")
        pos.add_argument("--around", type=int, help="Center the text on a search hit's start offset")
        read.add_argument("--limit", type=int, default=8000, help="Up to 64000 characters")
    export = commands.add_parser("export-notes", help="Save selected normalized notes as Markdown")
    export.add_argument("item_ids", nargs="*")
    _add_creator_filter(export)
    export.add_argument("--output-dir", type=Path, required=True)


def run_reader(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        reader = Reader()
        if args.reader_action == "search":
            if not args.query.strip() and args.scope != "meta":
                parser.error("provide search terms or use --scope meta to list items")
            result = reader.search(
                q=args.query,
                scope=args.scope,
                creator=args.creator,
                creator_match=args.creator_match,
                source=args.source,
                after=args.after,
                before=args.before,
                offset=args.offset,
                limit=args.limit,
            )
        elif args.reader_action in ("read", "source"):
            if args.around is not None and args.around < 0:
                parser.error("--around must be non-negative")
            scope = "source" if args.reader_action == "source" else "note"
            result = reader.read(args.item_id, scope, args.start, args.limit, args.around)
        else:
            creator = (args.creator or "").strip()
            if bool(creator) == bool(args.item_ids):
                parser.error("specify item IDs or a nonempty --creator, exclusively")
            ids = dict.fromkeys(args.item_ids or reader.by_creator(creator, creator_match=args.creator_match))
            if not ids:
                raise ValueError("No matching items")
            args.output_dir.mkdir(parents=True, exist_ok=True)
            saved, errors = [], []
            for item in ids:
                try:
                    saved.append(str(reader.export_note(item, args.output_dir)))
                except (OSError, ValueError) as exc:
                    errors.append({"item_id": item, "error": str(exc)})
            result = {"exported": saved, "errors": errors}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("errors") else 0
    except HTTPError as exc:
        print(f"KB HTTP {exc.code}: {exc.reason}. Check the item, filters and running KB version.", file=sys.stderr)
    except (OSError, ValueError) as exc:
        print(f"KB reader: {exc}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kb-reader", description=__doc__)
    add_reader_commands(parser)
    return run_reader(parser.parse_args(argv), parser)


if __name__ == "__main__":
    raise SystemExit(main())
