from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

from .ask_history import ask_history_result
from .config import NORMALIZE_MODES


_ValidatedSettings = TypeVar("_ValidatedSettings")
_UPSERT_APP_SETTING = """
    INSERT INTO app_settings (key, value, is_secret, updated_at)
    VALUES (:key, :value, :is_secret, :updated_at)
    ON CONFLICT(key) DO UPDATE SET
        value = excluded.value,
        is_secret = excluded.is_secret,
        updated_at = excluded.updated_at
"""
_DELETE_APP_SETTING = "DELETE FROM app_settings WHERE key = ?"
_INSERT_SERIES_DEFINITION = """
    INSERT INTO series_definitions (
        series_id, name, query_description, classifier_description,
        organization_name, creators_json, source_types_json, enabled,
        created_at, updated_at
    ) VALUES (
        :series_id, :name, :query_description, :classifier_description,
        :organization_name, :creators_json, :source_types_json, :enabled,
        :created_at, :updated_at
    )
"""
_SERIES_UPDATES = """
    name = :name,
    query_description = :query_description,
    classifier_description = :classifier_description,
    organization_name = :organization_name,
    creators_json = :creators_json,
    source_types_json = :source_types_json,
    enabled = :enabled,
    updated_at = :updated_at
"""


def _json_text(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _series_params(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "creators_json": _json_text(row.get("creators") or row.get("creators_json") or []),
        "source_types_json": _json_text(row.get("source_types") or row.get("source_types_json") or []),
    }


def _decode_json_fields(row: sqlite3.Row | None, fields: tuple[str, ...]) -> dict[str, Any] | None:
    if row is None:
        return None
    payload = dict(row)
    import json

    for field in fields:
        value = payload.get(field)
        if isinstance(value, str) and value:
            try:
                payload[field] = json.loads(value)
            except json.JSONDecodeError:
                pass
    return payload


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        try:
            self._init_schema()
        except Exception:
            self.conn.close()
            raise

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS creators (
                creator_id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,
                canonical_key TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                source_url TEXT,
                source_native TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS items (
                item_id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,
                canonical_key TEXT NOT NULL UNIQUE,
                source_url TEXT NOT NULL,
                title TEXT NOT NULL,
                creator_id TEXT,
                source_published_at TEXT NOT NULL,
                source_published_at_raw TEXT NOT NULL,
                source_timezone TEXT,
                ingested_at TEXT NOT NULL,
                group_key TEXT,
                group_title TEXT,
                sequence_no INTEGER,
                variant_label TEXT,
                source_native TEXT NOT NULL DEFAULT '{}',
                normalize_mode TEXT NOT NULL DEFAULT 'research',
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (creator_id) REFERENCES creators(creator_id)
            );

            CREATE INDEX IF NOT EXISTS idx_items_group_key ON items(group_key);
            CREATE INDEX IF NOT EXISTS idx_items_creator_id ON items(creator_id);

            CREATE TABLE IF NOT EXISTS assets (
                asset_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                asset_type TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                sha256 TEXT,
                size_bytes INTEGER,
                mime_type TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                UNIQUE(item_id, asset_type, rel_path),
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS processing_runs (
                run_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                tool_version TEXT,
                tool_config_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                error_text TEXT,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_processing_runs_item_stage
                ON processing_runs(item_id, stage);

            CREATE TABLE IF NOT EXISTS transcript_segments (
                segment_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                segment_index INTEGER NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER NOT NULL,
                text TEXT NOT NULL,
                avg_logprob REAL,
                no_speech_prob REAL,
                compression_ratio REAL,
                language TEXT,
                UNIQUE(item_id, segment_index),
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS normalized_notes (
                note_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL UNIQUE,
                provider TEXT NOT NULL,
                model_name TEXT NOT NULL,
                status TEXT NOT NULL,
                note_json TEXT NOT NULL DEFAULT '{}',
                generated_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                error_text TEXT,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_normalized_notes_item_status
                ON normalized_notes(item_id, status);

            CREATE TABLE IF NOT EXISTS normalize_stage_runs (
                stage_run_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                model TEXT,
                batch_id TEXT,
                input_hash TEXT,
                output_path TEXT,
                usage_json TEXT NOT NULL DEFAULT '{}',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                error_text TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(item_id, stage, input_hash),
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_normalize_stage_runs_item_stage
                ON normalize_stage_runs(item_id, stage, status);

            CREATE TABLE IF NOT EXISTS llm_usage_events (
                event_id TEXT PRIMARY KEY,
                scope_type TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT '',
                model TEXT,
                usage_json TEXT NOT NULL DEFAULT '{}',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_llm_usage_events_scope
                ON llm_usage_events(scope_type, scope_id, created_at);

            CREATE INDEX IF NOT EXISTS idx_llm_usage_events_operation
                ON llm_usage_events(operation, created_at);

            CREATE TABLE IF NOT EXISTS item_index_status (
                item_id TEXT PRIMARY KEY,
                backend TEXT NOT NULL DEFAULT 'sqlite',
                status TEXT NOT NULL,
                indexed_at TEXT,
                note_updated_at TEXT,
                document_count INTEGER NOT NULL DEFAULT 0,
                error_text TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS item_index_cleanup (
                target TEXT NOT NULL,
                item_id TEXT NOT NULL,
                generation INTEGER NOT NULL,
                pending INTEGER NOT NULL,
                PRIMARY KEY (target, item_id)
            );

            CREATE INDEX IF NOT EXISTS idx_item_index_cleanup_item
                ON item_index_cleanup(item_id);

            CREATE TABLE IF NOT EXISTS sync_states (
                source_type TEXT NOT NULL,
                source_key TEXT NOT NULL,
                source_url TEXT NOT NULL,
                rule_name TEXT,
                last_synced_at TEXT,
                last_successful_cursor TEXT,
                lookback_days INTEGER NOT NULL,
                overlap_days INTEGER NOT NULL,
                state_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (source_type, source_key)
            );

            CREATE TABLE IF NOT EXISTS ask_history (
                history_id TEXT PRIMARY KEY,
                query TEXT NOT NULL,
                limit_items INTEGER,
                result_json TEXT NOT NULL,
                answer_markdown TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS add_presets (
                preset_id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                target TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS series_definitions (
                series_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                query_description TEXT NOT NULL DEFAULT '',
                classifier_description TEXT NOT NULL DEFAULT '',
                organization_name TEXT,
                creators_json TEXT NOT NULL DEFAULT '[]',
                source_types_json TEXT NOT NULL DEFAULT '[]',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                is_secret INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            """
        )
        self.conn.executescript(
            """
            DROP TABLE IF EXISTS retrieval_units_fts;
            DROP TABLE IF EXISTS retrieval_units;
            DROP TABLE IF EXISTS ragflow_documents;
            """
        )
        self.conn.commit()
        self._ensure_normalize_mode()
        self._migrate_ask_history()

    def _ensure_normalize_mode(self) -> None:
        def has_column() -> bool:
            return any(row["name"] == "normalize_mode" for row in self.conn.execute("PRAGMA table_info(items)"))

        if not has_column():
            with self.conn:
                self.conn.execute("BEGIN IMMEDIATE")
                if not has_column():
                    self.conn.execute("ALTER TABLE items ADD COLUMN normalize_mode TEXT NOT NULL DEFAULT 'research'")

    def set_normalize_mode(self, item_ids: Iterable[str], mode: str) -> None:
        """Remember the choice across extraction failures without relabelling completed notes."""
        if mode not in NORMALIZE_MODES:
            raise ValueError("unknown normalize mode")
        with self.conn:
            self.conn.executemany(
                """UPDATE items SET normalize_mode = ? WHERE item_id = ?
                   AND NOT EXISTS (SELECT 1 FROM normalized_notes
                                   WHERE item_id = items.item_id AND status = 'succeeded')""",
                ((mode, item_id) for item_id in item_ids),
            )

    def _migrate_ask_history(self) -> None:
        if self.conn.execute("PRAGMA user_version").fetchone()[0] != 0:
            return
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if self.conn.execute("PRAGMA user_version").fetchone()[0] != 0:
                return
            # Read stable IDs first so each large result can be replaced and released individually.
            ids = self.conn.execute("SELECT history_id FROM ask_history ORDER BY history_id").fetchall()
            for (history_id,) in ids:
                row = self.conn.execute(
                    "SELECT query, answer_markdown, result_json FROM ask_history WHERE history_id = ?", (history_id,)
                ).fetchone()
                record = _decode_json_fields(row, ("result_json",))
                if record is None or not isinstance(record["result_json"], dict):
                    continue  # Preserve an unreadable legacy snapshot verbatim.
                result = ask_history_result(
                    record["result_json"], query=record["query"], answer_markdown=record["answer_markdown"]
                )
                self.conn.execute(
                    "UPDATE ask_history SET result_json = ? WHERE history_id = ?", (_json_text(result), history_id)
                )
            self.conn.execute("PRAGMA user_version = 1")

    def close(self) -> None:
        self.conn.close()

    def upsert_creator(self, creator: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO creators (
                creator_id, source_type, canonical_key, display_name, source_url,
                source_native, created_at, updated_at
            ) VALUES (
                :creator_id, :source_type, :canonical_key, :display_name, :source_url,
                :source_native, :created_at, :updated_at
            )
            ON CONFLICT(canonical_key) DO UPDATE SET
                display_name = excluded.display_name,
                source_url = excluded.source_url,
                source_native = excluded.source_native,
                updated_at = excluded.updated_at
            """,
            {**creator, "source_native": _json_text(creator["source_native"])},
        )
        self.conn.commit()

    def get_creator_by_key(self, canonical_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM creators WHERE canonical_key = ?",
            (canonical_key,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def get_creator_by_name(self, display_name: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT *
            FROM creators
            WHERE display_name = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (display_name,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def get_creator_by_source_url(self, source_url: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT *
            FROM creators
            WHERE source_url = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (source_url,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def list_creators(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT *
            FROM creators
            ORDER BY display_name COLLATE NOCASE ASC
            """
        ).fetchall()
        return [_decode_json_fields(row, ("source_native",)) for row in rows]

    def upsert_item(self, item: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO items (
                item_id, source_type, canonical_key, source_url, title, creator_id,
                source_published_at, source_published_at_raw, source_timezone, ingested_at,
                group_key, group_title, sequence_no, variant_label, source_native, status,
                updated_at
            ) VALUES (
                :item_id, :source_type, :canonical_key, :source_url, :title, :creator_id,
                :source_published_at, :source_published_at_raw, :source_timezone, :ingested_at,
                :group_key, :group_title, :sequence_no, :variant_label, :source_native, :status,
                :updated_at
            )
            ON CONFLICT(canonical_key) DO UPDATE SET
                source_url = excluded.source_url,
                title = excluded.title,
                creator_id = excluded.creator_id,
                source_published_at = excluded.source_published_at,
                source_published_at_raw = excluded.source_published_at_raw,
                source_timezone = excluded.source_timezone,
                group_key = excluded.group_key,
                group_title = excluded.group_title,
                sequence_no = excluded.sequence_no,
                variant_label = excluded.variant_label,
                source_native = excluded.source_native,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            {**item, "source_native": _json_text(item["source_native"])},
        )
        self.conn.commit()

    def get_item_by_key(self, canonical_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM items WHERE canonical_key = ?",
            (canonical_key,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE items.item_id = ?
            """,
            (item_id,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def get_item_by_source_url(self, source_url: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE items.source_url = ?
            ORDER BY items.updated_at DESC
            LIMIT 1
            """,
            (source_url,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def get_sync_state(self, source_type: str, source_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT *
            FROM sync_states
            WHERE source_type = ? AND source_key = ?
            """,
            (source_type, source_key),
        ).fetchone()
        return _decode_json_fields(row, ("state_json",))

    def upsert_sync_state(self, state: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO sync_states (
                source_type, source_key, source_url, rule_name, last_synced_at,
                last_successful_cursor, lookback_days, overlap_days, state_json, updated_at
            ) VALUES (
                :source_type, :source_key, :source_url, :rule_name, :last_synced_at,
                :last_successful_cursor, :lookback_days, :overlap_days, :state_json, :updated_at
            )
            ON CONFLICT(source_type, source_key) DO UPDATE SET
                source_url = excluded.source_url,
                rule_name = excluded.rule_name,
                last_synced_at = excluded.last_synced_at,
                last_successful_cursor = excluded.last_successful_cursor,
                lookback_days = excluded.lookback_days,
                overlap_days = excluded.overlap_days,
                state_json = excluded.state_json,
                updated_at = excluded.updated_at
            """,
            {**state, "state_json": _json_text(state.get("state_json", {}))},
        )
        self.conn.commit()

    def delete_sync_state(self, source_type: str, source_key: str) -> int:
        cursor = self.conn.execute(
            "DELETE FROM sync_states WHERE source_type = ? AND source_key = ?",
            (source_type, source_key),
        )
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def get_item_by_asset_sha256(
        self,
        sha256: str,
        *,
        asset_types: Iterable[str] | None = None,
    ) -> dict[str, Any] | None:
        sql = """
            SELECT items.*, creators.display_name AS creator_name
            FROM assets
            JOIN items ON items.item_id = assets.item_id
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE assets.sha256 = ?
        """
        params: list[Any] = [sha256]
        if asset_types is not None:
            asset_types = list(asset_types)
            if not asset_types:
                return None
            placeholders = ", ".join("?" for _ in asset_types)
            sql += f" AND assets.asset_type IN ({placeholders})"
            params.extend(asset_types)
        sql += " ORDER BY items.updated_at DESC LIMIT 1"
        row = self.conn.execute(sql, params).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def list_items(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            ORDER BY items.source_published_at DESC, items.sequence_no ASC, items.title ASC
            """
        ).fetchall()
        return [_decode_json_fields(row, ("source_native",)) for row in rows]

    def list_items_by_creator_id(self, creator_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE items.creator_id = ?
            ORDER BY items.source_published_at DESC, items.sequence_no ASC, items.title ASC
            """,
            (creator_id,),
        ).fetchall()
        return [_decode_json_fields(row, ("source_native",)) for row in rows]

    def list_bilibili_items_by_video_identity(self, *, bvid: str | None, aid: str | None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if bvid:
            clauses.append("json_extract(items.source_native, '$.bvid') = ?")
            params.append(bvid)
        if aid:
            clauses.append("json_extract(items.source_native, '$.aid') = ?")
            params.append(aid)
        if not clauses:
            return []
        sql = f"""
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE items.source_type = 'bilibili_video'
              AND ({' OR '.join(clauses)})
            ORDER BY items.sequence_no ASC, items.title ASC
        """
        rows = self.conn.execute(sql, params).fetchall()
        return [_decode_json_fields(row, ("source_native",)) for row in rows]

    def get_zsxq_item_by_topic_id(self, topic_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE json_extract(items.source_native, '$.platform') = 'zsxq'
              AND json_extract(items.source_native, '$.topic_id') = ?
            ORDER BY items.updated_at DESC
            LIMIT 1
            """,
            (topic_id,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def get_zsxq_item_by_file_id(self, file_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE json_extract(items.source_native, '$.platform') = 'zsxq'
              AND json_extract(items.source_native, '$.file_id') = ?
            ORDER BY items.updated_at DESC
            LIMIT 1
            """,
            (file_id,),
        ).fetchone()
        return _decode_json_fields(row, ("source_native",))

    def list_zsxq_items_by_group_id(self, group_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE json_extract(items.source_native, '$.platform') = 'zsxq'
              AND json_extract(items.source_native, '$.group_id') = ?
            ORDER BY items.source_published_at DESC, items.title ASC
            """,
            (group_id,),
        ).fetchall()
        return [_decode_json_fields(row, ("source_native",)) for row in rows]

    def list_tencent_meeting_items_by_recording_id(self, recording_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT items.*, creators.display_name AS creator_name
            FROM items
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE items.source_type = 'tencent_meeting_recording'
              AND json_extract(items.source_native, '$.platform') = 'tencent_meeting'
              AND json_extract(items.source_native, '$.recording_id') = ?
            ORDER BY items.source_published_at DESC, items.title ASC
            """,
            (recording_id,),
        ).fetchall()
        return [_decode_json_fields(row, ("source_native",)) for row in rows]

    def set_item_status(self, item_id: str, status: str, updated_at: str) -> None:
        self.conn.execute(
            "UPDATE items SET status = ?, updated_at = ? WHERE item_id = ?",
            (status, updated_at, item_id),
        )
        self.conn.commit()

    def upsert_asset(self, asset: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO assets (
                asset_id, item_id, asset_type, rel_path, sha256, size_bytes,
                mime_type, metadata_json, created_at
            ) VALUES (
                :asset_id, :item_id, :asset_type, :rel_path, :sha256, :size_bytes,
                :mime_type, :metadata_json, :created_at
            )
            ON CONFLICT(item_id, asset_type, rel_path) DO UPDATE SET
                sha256 = excluded.sha256,
                size_bytes = excluded.size_bytes,
                mime_type = excluded.mime_type,
                metadata_json = excluded.metadata_json
            """,
            {**asset, "metadata_json": _json_text(asset["metadata_json"])},
        )
        self.conn.commit()

    def get_assets(self, item_id: str, asset_type: str | None = None) -> list[dict[str, Any]]:
        if asset_type is None:
            rows = self.conn.execute(
                "SELECT * FROM assets WHERE item_id = ? ORDER BY asset_type, rel_path",
                (item_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM assets WHERE item_id = ? AND asset_type = ? ORDER BY rel_path",
                (item_id, asset_type),
            ).fetchall()
        return [_decode_json_fields(row, ("metadata_json",)) for row in rows]

    def create_run(self, run: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO processing_runs (
                run_id, item_id, stage, tool_name, tool_version, tool_config_json,
                status, started_at, finished_at, error_text
            ) VALUES (
                :run_id, :item_id, :stage, :tool_name, :tool_version, :tool_config_json,
                :status, :started_at, :finished_at, :error_text
            )
            """,
            {**run, "tool_config_json": _json_text(run["tool_config_json"])},
        )
        self.conn.commit()

    def finish_run(self, run_id: str, status: str, finished_at: str, error_text: str | None = None) -> None:
        self.conn.execute(
            """
            UPDATE processing_runs
            SET status = ?, finished_at = ?, error_text = ?
            WHERE run_id = ?
            """,
            (status, finished_at, error_text, run_id),
        )
        self.conn.commit()

    def replace_transcript_segments(self, item_id: str, segments: list[dict[str, Any]]) -> None:
        self.conn.execute("DELETE FROM transcript_segments WHERE item_id = ?", (item_id,))
        self.conn.executemany(
            """
            INSERT INTO transcript_segments (
                segment_id, item_id, segment_index, start_ms, end_ms, text,
                avg_logprob, no_speech_prob, compression_ratio, language
            ) VALUES (
                :segment_id, :item_id, :segment_index, :start_ms, :end_ms, :text,
                :avg_logprob, :no_speech_prob, :compression_ratio, :language
            )
            """,
            segments,
        )
        self.conn.commit()

    def snapshot_extraction(self, item_id: str, extracted_rel_path: str) -> dict[str, Any]:
        item = self.conn.execute(
            "SELECT status, updated_at FROM items WHERE item_id = ?", (item_id,)
        ).fetchone()
        assets = self.conn.execute(
            "SELECT * FROM assets WHERE item_id = ? AND rel_path GLOB ?", (item_id, f"{extracted_rel_path}/*")
        ).fetchall()
        segments = self.conn.execute(
            "SELECT * FROM transcript_segments WHERE item_id = ?", (item_id,)
        ).fetchall()
        return {
            "item": dict(item) if item is not None else None,
            "assets": [dict(asset) for asset in assets],
            "segments": [dict(segment) for segment in segments],
        }

    def restore_extraction(self, item_id: str, extracted_rel_path: str, snapshot: dict[str, Any]) -> None:
        with self.conn:
            item = snapshot["item"]
            if item is not None:
                self.conn.execute(
                    "UPDATE items SET status = ?, updated_at = ? WHERE item_id = ?",
                    (item["status"], item["updated_at"], item_id),
                )
            self.conn.execute(
                "DELETE FROM assets WHERE item_id = ? AND rel_path GLOB ?", (item_id, f"{extracted_rel_path}/*")
            )
            self.conn.executemany(
                """
                INSERT INTO assets (
                    asset_id, item_id, asset_type, rel_path, sha256, size_bytes, mime_type, metadata_json, created_at
                ) VALUES (
                    :asset_id, :item_id, :asset_type, :rel_path, :sha256, :size_bytes, :mime_type, :metadata_json, :created_at
                )
                """,
                snapshot["assets"],
            )
            self.conn.execute("DELETE FROM transcript_segments WHERE item_id = ?", (item_id,))
            self.conn.executemany(
                """
                INSERT INTO transcript_segments (
                    segment_id, item_id, segment_index, start_ms, end_ms, text,
                    avg_logprob, no_speech_prob, compression_ratio, language
                ) VALUES (
                    :segment_id, :item_id, :segment_index, :start_ms, :end_ms, :text,
                    :avg_logprob, :no_speech_prob, :compression_ratio, :language
                )
                """,
                snapshot["segments"],
            )

    def delete_assets(self, asset_ids: Iterable[str]) -> None:
        with self.conn:
            self.conn.executemany("DELETE FROM assets WHERE asset_id = ?", ((asset_id,) for asset_id in asset_ids))

    def load_transcript_segments(self, item_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT segment_index, start_ms, end_ms, text, language
            FROM transcript_segments
            WHERE item_id = ?
            ORDER BY segment_index ASC
            """,
            (item_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def upsert_normalized_note(self, note: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO normalized_notes (
                note_id, item_id, provider, model_name, status, note_json,
                generated_at, updated_at, error_text
            ) VALUES (
                :note_id, :item_id, :provider, :model_name, :status, :note_json,
                :generated_at, :updated_at, :error_text
            )
            ON CONFLICT(item_id) DO UPDATE SET
                provider = excluded.provider,
                model_name = excluded.model_name,
                status = excluded.status,
                note_json = excluded.note_json,
                generated_at = excluded.generated_at,
                updated_at = excluded.updated_at,
                error_text = excluded.error_text
            """,
            {**note, "note_json": _json_text(note["note_json"])},
        )
        self.conn.commit()

    def update_normalized_note_json(
        self, *, snapshot: dict[str, Any], note_json: dict[str, Any], updated_at: str
    ) -> bool:
        """Update only the successful revision that was read for classification."""
        cursor = self.conn.execute(
            """
            UPDATE normalized_notes SET note_json = ?, updated_at = ?
            WHERE item_id = ? AND note_id = ? AND status = 'succeeded' AND updated_at = ?
            """,
            (_json_text(note_json), updated_at, snapshot["item_id"], snapshot["note_id"], snapshot["updated_at"]),
        )
        self.conn.commit()
        return cursor.rowcount == 1

    def get_normalized_note(self, item_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT normalized_notes.*, items.title, creators.display_name AS creator_name
            FROM normalized_notes
            LEFT JOIN items ON items.item_id = normalized_notes.item_id
            LEFT JOIN creators ON creators.creator_id = items.creator_id
            WHERE normalized_notes.item_id = ?
            """,
            (item_id,),
        ).fetchone()
        return _decode_json_fields(row, ("note_json",))

    def list_normalized_notes(self, item_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT normalized_notes.*, items.title, creators.display_name AS creator_name
            FROM normalized_notes
            LEFT JOIN items ON items.item_id = normalized_notes.item_id
            LEFT JOIN creators ON creators.creator_id = items.creator_id
        """
        params: list[Any] = []
        if item_ids is not None:
            item_ids = list(item_ids)
            if not item_ids:
                return []
            placeholders = ", ".join("?" for _ in item_ids)
            sql += f" WHERE normalized_notes.item_id IN ({placeholders})"
            params.extend(item_ids)
        sql += " ORDER BY normalized_notes.generated_at DESC"
        rows = self.conn.execute(sql, params).fetchall()
        return [_decode_json_fields(row, ("note_json",)) for row in rows]

    def delete_normalized_note(self, item_id: str) -> None:
        self.conn.execute("DELETE FROM normalized_notes WHERE item_id = ?", (item_id,))
        self.conn.execute("DELETE FROM item_index_status WHERE item_id = ?", (item_id,))
        self.conn.commit()

    def upsert_item_index_status(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO item_index_status (
                item_id, backend, status, indexed_at, note_updated_at,
                document_count, error_text, updated_at
            ) VALUES (
                :item_id, :backend, :status, :indexed_at, :note_updated_at,
                :document_count, :error_text, :updated_at
            )
            ON CONFLICT(item_id) DO UPDATE SET
                backend = excluded.backend,
                status = excluded.status,
                indexed_at = excluded.indexed_at,
                note_updated_at = excluded.note_updated_at,
                document_count = excluded.document_count,
                error_text = excluded.error_text,
                updated_at = excluded.updated_at
            """,
            {
                "backend": "sqlite",
                "indexed_at": None,
                "note_updated_at": None,
                "document_count": 0,
                "error_text": None,
                **row,
            },
        )
        self.conn.commit()

    def get_item_index_status(self, item_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT *
            FROM item_index_status
            WHERE item_id = ?
            """,
            (item_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_item_index_statuses(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM item_index_status").fetchall()
        return [dict(row) for row in rows]

    def delete_item_index_status(self, item_id: str) -> None:
        self.conn.execute("DELETE FROM item_index_status WHERE item_id = ?", (item_id,))
        self.conn.commit()

    def clear_item_index_statuses(self) -> None:
        self.conn.execute("DELETE FROM item_index_status")
        self.conn.commit()

    def remember_index_target(self, target: str, item_id: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO item_index_cleanup (target, item_id, generation, pending) VALUES (?, ?, 0, 0)",
                (target, item_id),
            )

    def index_targets_for_item(self, item_id: str) -> set[str]:
        rows = self.conn.execute("SELECT target FROM item_index_cleanup WHERE item_id = ?", (item_id,))
        return {str(row["target"]) for row in rows}

    def queue_index_cleanup(
        self, target: str, item_ids: Iterable[str], *, include_known_targets: bool = False
    ) -> None:
        ids = set(item_ids)
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO item_index_cleanup (target, item_id, generation, pending)
                VALUES (?, ?, 1, 1)
                ON CONFLICT(target, item_id) DO UPDATE SET
                    generation = generation + 1,
                    pending = 1
                WHERE pending = 0
                """,
                ((target, item_id) for item_id in ids),
            )
            if include_known_targets:
                self.conn.executemany(
                    """
                    UPDATE item_index_cleanup
                    SET generation = generation + 1, pending = 1
                    WHERE item_id = ? AND pending = 0
                    """,
                    ((item_id,) for item_id in ids),
                )
            self.conn.executemany("DELETE FROM item_index_status WHERE item_id = ?", ((item_id,) for item_id in ids))

    def get_index_generation(self, target: str, item_id: str) -> int:
        row = self.conn.execute(
            "SELECT generation FROM item_index_cleanup WHERE target = ? AND item_id = ?", (target, item_id)
        ).fetchone()
        return int(row["generation"]) if row is not None else 0

    def pending_index_cleanup(self, target: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT item_id FROM item_index_cleanup WHERE target = ? AND pending = 1 ORDER BY item_id",
            (target,),
        ).fetchall()
        return [str(row["item_id"]) for row in rows]

    def complete_index_cleanup(self, target: str, item_ids: Iterable[str]) -> None:
        with self.conn:
            self.conn.executemany(
                "UPDATE item_index_cleanup SET pending = 0 WHERE target = ? AND item_id = ?",
                ((target, item_id) for item_id in item_ids),
            )

    def searchable_item_ids(self, target: str, item_ids: Iterable[str]) -> set[str]:
        ids = list(set(item_ids))
        if not ids:
            return set()
        placeholders = ", ".join("?" for _ in ids)
        rows = self.conn.execute(
            f"""
            SELECT normalized_notes.item_id
            FROM normalized_notes
            LEFT JOIN item_index_cleanup
                ON item_index_cleanup.item_id = normalized_notes.item_id AND item_index_cleanup.target = ?
            WHERE normalized_notes.item_id IN ({placeholders})
              AND normalized_notes.status = 'succeeded'
              AND COALESCE(item_index_cleanup.pending, 0) = 0
            """,
            [target, *ids],
        ).fetchall()
        return {str(row["item_id"]) for row in rows}

    def upsert_normalize_stage_run(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO normalize_stage_runs (
                stage_run_id, item_id, stage, status, model, batch_id, input_hash,
                output_path, usage_json, metadata_json, error_text, created_at, updated_at
            ) VALUES (
                :stage_run_id, :item_id, :stage, :status, :model, :batch_id, :input_hash,
                :output_path, :usage_json, :metadata_json, :error_text, :created_at, :updated_at
            )
            ON CONFLICT(item_id, stage, input_hash) DO UPDATE SET
                status = excluded.status,
                model = excluded.model,
                batch_id = excluded.batch_id,
                output_path = excluded.output_path,
                usage_json = excluded.usage_json,
                metadata_json = excluded.metadata_json,
                error_text = excluded.error_text,
                updated_at = excluded.updated_at
            """,
            {
                **row,
                "usage_json": _json_text(row.get("usage_json") or {}),
                "metadata_json": _json_text(row.get("metadata_json") or {}),
            },
        )
        self.conn.commit()

    def get_normalize_stage_run(self, item_id: str, stage: str, input_hash: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT *
            FROM normalize_stage_runs
            WHERE item_id = ? AND stage = ? AND input_hash = ?
            """,
            (item_id, stage, input_hash),
        ).fetchone()
        return _decode_json_fields(row, ("usage_json", "metadata_json"))

    def list_normalize_stage_runs(self, item_id: str | None = None) -> list[dict[str, Any]]:
        if item_id is None:
            rows = self.conn.execute(
                "SELECT * FROM normalize_stage_runs ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM normalize_stage_runs WHERE item_id = ? ORDER BY updated_at DESC",
                (item_id,),
            ).fetchall()
        return [_decode_json_fields(row, ("usage_json", "metadata_json")) for row in rows]

    def delete_normalize_stage_runs(self, item_id: str) -> None:
        self.conn.execute("DELETE FROM normalize_stage_runs WHERE item_id = ?", (item_id,))
        self.conn.commit()

    def insert_llm_usage_event(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO llm_usage_events (
                event_id, scope_type, scope_id, operation, provider, model,
                usage_json, metadata_json, created_at
            ) VALUES (
                :event_id, :scope_type, :scope_id, :operation, :provider, :model,
                :usage_json, :metadata_json, :created_at
            )
            """,
            {
                **row,
                "usage_json": _json_text(row.get("usage_json") or {}),
                "metadata_json": _json_text(row.get("metadata_json") or {}),
            },
        )
        self.conn.commit()

    def list_llm_usage_events(
        self,
        *,
        scope_type: str | None = None,
        scope_id: str | None = None,
        operation: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope_type is not None:
            clauses.append("scope_type = ?")
            params.append(scope_type)
        if scope_id is not None:
            clauses.append("scope_id = ?")
            params.append(scope_id)
        if operation is not None:
            clauses.append("operation = ?")
            params.append(operation)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM llm_usage_events{where} ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, int(limit))],
        ).fetchall()
        return [_decode_json_fields(row, ("usage_json", "metadata_json")) for row in rows]

    def delete_items(self, item_ids: Iterable[str]) -> int:
        item_ids = [str(item_id) for item_id in item_ids]
        if not item_ids:
            return 0
        placeholders = ", ".join("?" for _ in item_ids)
        cursor = self.conn.execute(
            f"DELETE FROM items WHERE item_id IN ({placeholders})",
            item_ids,
        )
        self.conn.execute(
            """
            DELETE FROM creators
            WHERE creator_id NOT IN (
                SELECT DISTINCT creator_id
                FROM items
                WHERE creator_id IS NOT NULL
            )
            """
        )
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def insert_ask_history(self, row: dict[str, Any]) -> dict[str, Any]:
        result = ask_history_result(row["result_json"], query=row["query"], answer_markdown=row["answer_markdown"])
        self.conn.execute(
            """
            INSERT INTO ask_history (
                history_id, query, limit_items, result_json, answer_markdown, created_at
            ) VALUES (
                :history_id, :query, :limit_items, :result_json, :answer_markdown, :created_at
            )
            """,
            {**row, "result_json": _json_text(result)},
        )
        self.conn.commit()
        return result

    def list_ask_history(self, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT *
            FROM ask_history
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [_decode_json_fields(row, ("result_json",)) for row in rows]

    def delete_ask_history(self, history_id: str) -> int:
        cursor = self.conn.execute("DELETE FROM ask_history WHERE history_id = ?", (history_id,))
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def list_add_presets(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT *
            FROM add_presets
            ORDER BY updated_at DESC, label COLLATE NOCASE ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def insert_add_preset(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO add_presets (
                preset_id, label, target, created_at, updated_at
            ) VALUES (
                :preset_id, :label, :target, :created_at, :updated_at
            )
            """,
            row,
        )
        self.conn.commit()

    def delete_add_preset(self, preset_id: str) -> int:
        cursor = self.conn.execute("DELETE FROM add_presets WHERE preset_id = ?", (preset_id,))
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def list_series_definitions(self, *, include_disabled: bool = False) -> list[dict[str, Any]]:
        sql = """
            SELECT *
            FROM series_definitions
        """
        params: list[Any] = []
        if not include_disabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY name COLLATE NOCASE ASC, series_id ASC"
        rows = self.conn.execute(sql, params).fetchall()
        return [_decode_json_fields(row, ("creators_json", "source_types_json")) for row in rows]

    def insert_series_definition(self, row: dict[str, Any]) -> bool:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.execute(
                _INSERT_SERIES_DEFINITION + " ON CONFLICT(series_id) DO NOTHING",
                _series_params(row),
            )
            return cursor.rowcount == 1

    def update_series_definition(self, row: dict[str, Any]) -> bool:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.execute(
                f"UPDATE series_definitions SET {_SERIES_UPDATES} WHERE series_id = :series_id",
                _series_params(row),
            )
            return cursor.rowcount == 1

    def upsert_series_definition(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            _INSERT_SERIES_DEFINITION + " ON CONFLICT(series_id) DO UPDATE SET " + _SERIES_UPDATES,
            _series_params(row),
        )
        self.conn.commit()

    def delete_series_definition(self, series_id: str) -> int:
        cursor = self.conn.execute("DELETE FROM series_definitions WHERE series_id = ?", (series_id,))
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def list_app_settings(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT *
            FROM app_settings
            ORDER BY key COLLATE NOCASE ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def upsert_app_setting(self, row: dict[str, Any]) -> None:
        self.conn.execute(_UPSERT_APP_SETTING, row)
        self.conn.commit()

    def delete_app_setting(self, key: str) -> int:
        cursor = self.conn.execute(_DELETE_APP_SETTING, (key,))
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def apply_app_settings(
        self,
        upserts: list[dict[str, Any]],
        resets: list[str],
        validate: Callable[[Iterable[dict[str, Any]]], _ValidatedSettings],
    ) -> tuple[_ValidatedSettings, int]:
        # Use a dedicated connection so commits from other handlers cannot affect this transaction.
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            candidate = {row["key"]: dict(row) for row in conn.execute("SELECT * FROM app_settings")}
            for key in resets:
                candidate.pop(key, None)
            rows = []
            for row in upserts:
                key = row["key"]
                is_secret = row["is_secret"] or candidate.get(key, {}).get("is_secret", 0)
                updated = {**row, "is_secret": is_secret}
                candidate[key] = updated
                rows.append(updated)
            settings = validate(candidate.values())
            deleted = conn.executemany(_DELETE_APP_SETTING, ((key,) for key in resets)).rowcount
            conn.executemany(_UPSERT_APP_SETTING, rows)
        return settings, deleted
