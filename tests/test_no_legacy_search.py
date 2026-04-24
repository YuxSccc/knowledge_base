from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.cli import build_parser
from personal_kb.config import AppPaths
from personal_kb.db import Database


class NoLegacySearchTests(unittest.TestCase):
    def test_database_does_not_create_local_retrieval_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = AppPaths.from_root(Path(tmp))
            paths.ensure()
            db = Database(paths.meta_db)
            try:
                names = {
                    str(row["name"])
                    for row in db.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
                    ).fetchall()
                }
            finally:
                db.close()

        self.assertNotIn("retrieval_units", names)
        self.assertNotIn("retrieval_units_fts", names)
        self.assertNotIn("ragflow_documents", names)

    def test_cli_does_not_register_legacy_search_commands(self) -> None:
        parser = build_parser()
        subparsers_action = next(action for action in parser._actions if action.dest == "command")
        commands = set(subparsers_action.choices)
        self.assertNotIn("ragflow-sync", commands)
        self.assertNotIn("ragflow-delete", commands)
        self.assertNotIn("delete-index", commands)
        self.assertNotIn("search", commands)
        self.assertNotIn("ask", commands)
        self.assertIn("index", commands)
        self.assertIn("index-delete", commands)
        self.assertIn("retrieve", commands)


if __name__ == "__main__":
    unittest.main()
