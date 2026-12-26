"""The cross-project client must not open a local database or send a prompt."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from personal_kb import cli
from personal_kb.reader import main


@pytest.fixture(autouse=True)
def no_db(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the reader must only use the HTTP API")

    monkeypatch.setattr(cli, "KnowledgeBaseApp", forbidden)


@contextmanager
def api(monkeypatch):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path)
            args = {k: vs[0] for k, vs in parse_qs(path.query).items()}
            calls.append((path.path, args))
            if path.path == "/api/kb/search":
                rows = [
                    {
                        "item_id": i,
                        "title": "../演示",
                        "creator": "讲者",
                        "published_at": "2026-01-01",
                        "scope": args["scope"],
                        "start": 3,
                        "snippet": "原文",
                        "has_note": i == "b",
                    }
                    for i in ("a", "b")
                ]
                offset = int(args["offset"])
                output = {"hits": rows[offset : offset + 1], "total": len(rows), "limit": 1, "offset": offset}
            elif path.path in ("/api/kb/read/a", "/api/kb/read/b"):
                text = "时间😀原文正文"
                start = int(args["start"])
                chunk = text[start : start + min(int(args["limit"]), 4)]
                end = start + len(chunk)
                output = {
                    "text": chunk,
                    "total": len(text),
                    "start": start,
                    "scope": args["scope"],
                    "title": "../演示",
                    "item_id": path.path[-1],
                    "creator": "讲者",
                    "published_at": "2026",
                    "next_start": end if end < len(text) else None,
                }
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(output).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setenv("KB_READER_URL", f"http://127.0.0.1:{server.server_port}")
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield calls
        finally:
            server.shutdown()
            worker.join()


def test_search_from_another_project_and_read_context(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    with api(monkeypatch) as calls:
        assert (
            cli.main(
                [
                    "reader",
                    "search",
                    "执行 偏差",
                    "--scope",
                    "source",
                    "--creator",
                    "讲者",
                    "--after",
                    "2026-01-01",
                    "--limit",
                    "1",
                ]
            )
            == 0
        )
        (hit,) = json.loads(capsys.readouterr().out)["hits"]
        assert "#library?item=a&scope=source&start=3" in hit["url"]
        assert calls[0][1]["q"] == "执行 偏差" and calls[0][1]["creator"] == "讲者"
        assert calls[0][1]["creator_match"] == "exact"
        assert calls[0][1]["after"] == "2026-01-01"
        assert cli.main(["reader", "source", "a", "--start", "3", "--limit", "4"]) == 0
        assert json.loads(capsys.readouterr().out)["text"] == "原文正文"
        assert main(["read", "a", "--around", "3", "--limit", "4"]) == 0
        assert json.loads(capsys.readouterr().out)["text"] == "间😀原文"
        assert calls[-1][1]["scope"] == "note"
    assert not list(tmp_path.iterdir())


def test_bulk_export_pages_names_and_no_overwrite(monkeypatch, tmp_path, capsys):
    with api(monkeypatch) as calls:
        assert cli.main(["reader", "export-notes", "--creator", "讲者", "--output-dir", str(tmp_path)]) == 0
        assert [args["creator_match"] for path, args in calls if path.endswith("/search")] == ["exact", "exact"]
        files = list(tmp_path.glob("*.md"))
        assert len(files) == 2
        assert all("时间😀原文正文" in path.read_text(encoding="utf-8") for path in files)
        for path in files:
            path.write_text("preserve", encoding="utf-8")
        assert main(["export-notes", "a", "missing", "--output-dir", str(tmp_path)]) != 0
        assert all(path.read_text() == "preserve" for path in files)
        assert "missing" in str(capsys.readouterr())


def test_export_rejects_unexpected_authors_from_an_older_server(monkeypatch, tmp_path, capsys):
    with api(monkeypatch) as calls:
        arguments = ["export-notes", "--creator", "讲", "--output-dir", str(tmp_path)]
        assert main(arguments) == 1
        assert "creator" in capsys.readouterr().err
        assert not list(tmp_path.iterdir())
        assert all(path.endswith("/search") for path, _ in calls)
        assert main([*arguments, "--creator-match", "contains"]) == 0
        assert len(list(tmp_path.glob("*.md"))) == 2
        assert main(["search", "--scope", "meta", "--creator", "讲", "--creator-match", "contains"]) == 0
        assert calls[-1][1]["creator_match"] == "contains"


def test_reader_only_accepts_local_destinations_and_known_ids(monkeypatch, capsys):
    with api(monkeypatch) as calls:
        assert main(["read", "missing"]) != 0
        assert "404" in capsys.readouterr().err
        assert main(["read", "../settings"]) != 0
        monkeypatch.setenv("KB_READER_URL", "https://example.invalid")
        assert main(["search", "test"]) != 0
        assert len(calls) == 1


def test_export_requires_an_explicit_selection(tmp_path):
    with pytest.raises(SystemExit):
        main(["export-notes", "--output-dir", str(tmp_path)])


def test_metadata_links_fall_back_to_original_when_note_is_missing(monkeypatch, capsys):
    with api(monkeypatch):
        assert main(["search", "--scope", "meta"]) == 0
        (hit,) = json.loads(capsys.readouterr().out)["hits"]
        assert "#library?item=a&scope=source&start=0" in hit["url"]
        assert main(["search", "--scope", "meta", "--offset", "1"]) == 0
        (hit,) = json.loads(capsys.readouterr().out)["hits"]
        assert "#library?item=b&scope=note&start=0" in hit["url"]
