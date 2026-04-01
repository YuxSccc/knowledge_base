from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable


def _json_text(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)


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
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()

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

            CREATE TABLE IF NOT EXISTS retrieval_units (
                unit_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                source_stage TEXT NOT NULL,
                unit_type TEXT NOT NULL,
                creator TEXT NOT NULL,
                title TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_url TEXT NOT NULL,
                published_at TEXT NOT NULL,
                published_at_ts INTEGER NOT NULL,
                text TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_retrieval_units_item_stage
                ON retrieval_units(item_id, source_stage);
            CREATE INDEX IF NOT EXISTS idx_retrieval_units_type
                ON retrieval_units(unit_type);
            CREATE INDEX IF NOT EXISTS idx_retrieval_units_published_at_ts
                ON retrieval_units(published_at_ts);
            CREATE INDEX IF NOT EXISTS idx_retrieval_units_creator
                ON retrieval_units(creator);

            CREATE VIRTUAL TABLE IF NOT EXISTS retrieval_units_fts USING fts5(
                unit_id UNINDEXED,
                tokenized_text
            );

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
            """
        )
        self.conn.commit()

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
        self.conn.commit()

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

    def get_retrieval_unit_stages(self, item_id: str) -> set[str]:
        rows = self.conn.execute(
            """
            SELECT DISTINCT source_stage
            FROM retrieval_units
            WHERE item_id = ?
            """,
            (item_id,),
        ).fetchall()
        return {str(row["source_stage"]) for row in rows}

    def get_retrieval_unit_ids(
        self,
        *,
        item_ids: Iterable[str] | None = None,
        source_stage: str | None = None,
    ) -> list[str]:
        sql = "SELECT unit_id FROM retrieval_units"
        clauses: list[str] = []
        params: list[Any] = []
        if item_ids is not None:
            item_ids = list(item_ids)
            if not item_ids:
                return []
            placeholders = ", ".join("?" for _ in item_ids)
            clauses.append(f"item_id IN ({placeholders})")
            params.extend(item_ids)
        if source_stage is not None:
            clauses.append("source_stage = ?")
            params.append(source_stage)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        rows = self.conn.execute(sql, params).fetchall()
        return [str(row["unit_id"]) for row in rows]

    def replace_retrieval_units(self, item_id: str, units: list[dict[str, Any]]) -> None:
        self.delete_retrieval_units(item_ids=[item_id])
        if not units:
            return
        self.conn.executemany(
            """
            INSERT INTO retrieval_units (
                unit_id, item_id, source_stage, unit_type, creator, title, source_type,
                source_url, published_at, published_at_ts, text, metadata_json,
                created_at, updated_at
            ) VALUES (
                :unit_id, :item_id, :source_stage, :unit_type, :creator, :title, :source_type,
                :source_url, :published_at, :published_at_ts, :text, :metadata_json,
                :created_at, :updated_at
            )
            """,
            [{**unit, "metadata_json": _json_text(unit["metadata_json"])} for unit in units],
        )
        self.conn.executemany(
            "INSERT INTO retrieval_units_fts (unit_id, tokenized_text) VALUES (?, ?)",
            [(unit["unit_id"], str(unit["tokenized_text"])) for unit in units],
        )
        self.conn.commit()

    def delete_retrieval_units(
        self,
        *,
        item_ids: Iterable[str] | None = None,
        source_stage: str | None = None,
    ) -> list[str]:
        unit_ids = self.get_retrieval_unit_ids(item_ids=item_ids, source_stage=source_stage)
        if not unit_ids:
            return []
        placeholders = ", ".join("?" for _ in unit_ids)
        self.conn.execute(f"DELETE FROM retrieval_units_fts WHERE unit_id IN ({placeholders})", unit_ids)
        self.conn.execute(f"DELETE FROM retrieval_units WHERE unit_id IN ({placeholders})", unit_ids)
        self.conn.commit()
        return unit_ids

    def clear_retrieval_units(self) -> None:
        self.conn.execute("DELETE FROM retrieval_units_fts")
        self.conn.execute("DELETE FROM retrieval_units")
        self.conn.commit()

    def query_retrieval_units_fts(
        self,
        *,
        tokenized_query: str,
        creator: str | None,
        source_types: list[str],
        unit_types: list[str],
        published_at_gte: str | None,
        published_at_lte: str | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT retrieval_units.*, bm25(retrieval_units_fts) AS rank_score
            FROM retrieval_units_fts
            JOIN retrieval_units ON retrieval_units.unit_id = retrieval_units_fts.unit_id
            WHERE retrieval_units_fts MATCH ?
        """
        params: list[Any] = [tokenized_query]
        sql, params = self._append_retrieval_filters(
            sql,
            params,
            creator=creator,
            source_types=source_types,
            unit_types=unit_types,
            published_at_gte=published_at_gte,
            published_at_lte=published_at_lte,
        )
        sql += " ORDER BY rank_score ASC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._decode_retrieval_row(row, rank_score=True) for row in rows]

    def query_retrieval_units_filtered(
        self,
        *,
        creator: str | None,
        source_types: list[str],
        unit_types: list[str],
        published_at_gte: str | None,
        published_at_lte: str | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        sql = "SELECT retrieval_units.* FROM retrieval_units WHERE 1=1"
        params: list[Any] = []
        sql, params = self._append_retrieval_filters(
            sql,
            params,
            creator=creator,
            source_types=source_types,
            unit_types=unit_types,
            published_at_gte=published_at_gte,
            published_at_lte=published_at_lte,
        )
        sql += " ORDER BY published_at DESC, unit_id ASC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._decode_retrieval_row(row) for row in rows]

    def _append_retrieval_filters(
        self,
        sql: str,
        params: list[Any],
        *,
        creator: str | None,
        source_types: list[str],
        unit_types: list[str],
        published_at_gte: str | None,
        published_at_lte: str | None,
    ) -> tuple[str, list[Any]]:
        if creator:
            sql += " AND retrieval_units.creator = ?"
            params.append(creator)
        if source_types:
            placeholders = ", ".join("?" for _ in source_types)
            sql += f" AND retrieval_units.source_type IN ({placeholders})"
            params.extend(source_types)
        if unit_types:
            placeholders = ", ".join("?" for _ in unit_types)
            sql += f" AND retrieval_units.unit_type IN ({placeholders})"
            params.extend(unit_types)
        if published_at_gte:
            sql += " AND retrieval_units.published_at >= ?"
            params.append(published_at_gte)
        if published_at_lte:
            sql += " AND retrieval_units.published_at <= ?"
            params.append(published_at_lte)
        return sql, params

    def _decode_retrieval_row(self, row: sqlite3.Row, *, rank_score: bool = False) -> dict[str, Any]:
        payload = _decode_json_fields(row, ("metadata_json",)) or {}
        if rank_score:
            payload["score"] = round(float(-payload.pop("rank_score")), 6)
        return payload
