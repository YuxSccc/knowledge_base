from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from filelock import FileLock, Timeout

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.app import KnowledgeBaseApp
from personal_kb.ingest_common import register_file_asset
from personal_kb.retrieval.embedding_identity import EmbeddingSpace
from personal_kb.retrieval.local_index import LocalIndex
from personal_kb.storage import item_paths, stable_id, write_json

NOW = "2026-06-01T00:00:00+00:00"
INDEX_CLIENT = "personal_kb.retrieval.indexing.LocalIndex"
INDEX_UUID = "offline-test-index-uuid"


class OfflineCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = KnowledgeBaseApp(self.root)
        self.addCleanup(lambda: self.app.db.close())

    def test_settings_reload_rebinds_one_cleanup_for_extract_and_manual_delete(self) -> None:
        original = self.app.item_cleanup
        self.assertIs(original, self.app.extractor.item_cleanup)
        self.app.reload_settings()
        cleanup = self.app.item_cleanup
        self.assertIsNot(original, cleanup)
        self.assertIs(cleanup, self.app.extractor.item_cleanup)
        self.assertIs(cleanup.normalizer, self.app.normalizer)
        self.assertIs(cleanup.indexer, self.app.index_service)
        with patch.object(self.app.normalizer, "delete_notes", return_value={"count": 0}) as delete:
            self.app.delete_resolved_notes([])
            self.app.extractor.item_cleanup.remove_local_notes([], after_extraction=True)
        self.assertEqual(delete.call_count, 2)

    def _seed(self, item_id: str, *, source_type: str = "text_document") -> Path:
        self.app.db.upsert_item(
            {
                "item_id": item_id,
                "source_type": source_type,
                "canonical_key": item_id,
                "source_url": f"https://example.com/{item_id}",
                "title": item_id,
                "creator_id": None,
                "source_published_at": NOW,
                "source_published_at_raw": NOW,
                "source_timezone": None,
                "ingested_at": NOW,
                "group_key": None,
                "group_title": None,
                "sequence_no": None,
                "variant_label": None,
                "source_native": {},
                "status": "extracted",
                "updated_at": NOW,
            }
        )
        paths = item_paths(self.app.paths, item_id)
        paths.ensure()
        raw_path = paths.raw_dir / ("source.pdf" if source_type == "pdf_document" else "source.txt")
        raw_path.write_text("First revision", encoding="utf-8")
        register_file_asset(self.app.db, root=self.root, item_id=item_id, asset_type="raw_document", path=raw_path, metadata_json={})
        note = {"schema_version": 3, "topic_cards": [{"topic": item_id, "summary": "Old indexed summary"}]}
        self.app.db.upsert_normalized_note(
            {
                "note_id": f"note_{item_id}",
                "item_id": item_id,
                "provider": "test",
                "model_name": "test",
                "status": "succeeded",
                "note_json": note,
                "generated_at": NOW,
                "updated_at": NOW,
                "error_text": None,
            }
        )
        write_json(paths.normalized_dir / "structured_note.json", note)
        self.app.db.upsert_item_index_status(
            {
                "item_id": item_id,
                "status": "succeeded",
                "indexed_at": NOW,
                "note_updated_at": NOW,
                "document_count": 1,
                "updated_at": NOW,
            }
        )
        return raw_path

    def test_extract_skips_deleted_snapshot_and_continues_with_next_item(self) -> None:
        self._seed("item_removed")
        self._seed("item_current")
        snapshots = [self.app.db.get_item(item_id) for item_id in ("item_removed", "item_current")]
        self.app.delete_item("item_removed")

        removed, current = self.app.extractor.extract_items(snapshots, force=True)

        self.assertFalse(item_paths(self.app.paths, "item_removed").item_dir.exists())
        self.assertIsNone(self.app.db.get_item("item_removed"))
        self.assertEqual(removed["status"], "skipped")
        self.assertEqual(removed["reason"], "item_deleted")
        self.assertEqual(current["status"], "extracted")

    def test_item_delete_acquires_extraction_lock_before_index_lock(self) -> None:
        self._seed("item_doc")
        lock_name = stable_id("item", "item_doc", length=32)
        extraction_lock = FileLock(self.app.paths.tool_cache_dir / "extract_locks" / f"{lock_name}.lock")
        index_lock = self.app.index_service.index_lock

        def check_lock_order():
            with self.assertRaises(Timeout), extraction_lock.acquire(timeout=0):
                pass
            return index_lock()

        with (
            patch.object(self.app.index_service, "index_lock", side_effect=check_lock_order) as acquire,
            patch.object(self.app.index_service, "delete_items_best_effort"),
        ):
            result = self.app.delete_item("item_doc")
        acquire.assert_called_once()
        self.assertEqual(result["count"], 1)

    def test_failed_file_delete_does_not_discard_note_or_index_state(self) -> None:
        path = self._seed("item_locked")
        with patch("personal_kb.item_cleanup.shutil.rmtree", side_effect=PermissionError("locked")):
            result = self.app.delete_item("item_locked")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["count"], 0)
        self.assertTrue(path.exists())
        self.assertIsNotNone(self.app.db.get_normalized_note("item_locked"))
        self.assertEqual(self.app.db.get_item_index_status("item_locked")["status"], "succeeded")
        self.assertFalse(self.app.index_service.pending_index_cleanup())
        result = self.app.delete_item("item_locked")
        self.assertEqual(result["note_cleanup"]["count"], 1)
        self.assertIsNone(self.app.db.get_normalized_note("item_locked"))
        self.assertFalse(path.exists())

    def test_deleted_item_is_excluded_from_retrieval_and_cleanup_survives_restart(self) -> None:
        self._seed("item_removed")
        self._seed("item_current")
        self._seed("item_failed")
        vector = [0.1] * self.app.settings.embedding_dimension
        with patch.object(self.app.index_service.embedding_client, "embed_texts", return_value=[vector]):
            self.assertEqual([entry["status"] for entry in self.app.index()], ["indexed"] * 3)
        failed_note = self.app.db.get_normalized_note("item_failed")
        self.app.db.upsert_normalized_note({**failed_note, "status": "failed", "note_json": {}})
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.side_effect = RuntimeError("index unavailable")
            deleted = self.app.delete_item("item_removed")
        self.assertEqual(deleted["count"], 1)
        self.assertEqual(deleted["index_cleanup"]["status"], "failed")
        self.assertIsNone(self.app.db.get_item("item_removed"))
        self.app.db.close()
        self.app = KnowledgeBaseApp(self.root)

        index = LocalIndex(paths=self.app.paths, settings=self.app.settings)
        self.assertEqual(self.app.index_service.pending_index_cleanup(), ["item_removed"])
        with index.reader() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0], 3)
        parse_artifact = SimpleNamespace(validated_schema={"mode": "topic_summary"}, catalog={}, to_dict=lambda: {})
        with (
            patch("personal_kb.retrieval.search.RemoteOneShotQuerySchemaParser") as parser,
            patch.object(self.app.retrieval_service.embedding_client, "embed_query", return_value=vector),
            patch.object(self.app.retrieval_service.rerank_client, "rerank", side_effect=RuntimeError("unavailable")),
        ):
            parser.return_value.parse.return_value = parse_artifact
            retrieved = self.app.retrieve("summary")
        self.assertEqual([hit["item_id"] for hit in retrieved["bm25_hits"]], ["item_current"])
        self.assertEqual([hit["item_id"] for hit in retrieved["vector_hits"]], ["item_current"])

        retried = self.app.index_delete("item_removed")
        self.assertEqual(retried["item_ids"], ["item_removed"])
        self.assertEqual(retried["result"]["deleted"], 1)
        self.assertFalse(self.app.index_service.pending_index_cleanup())
        with index.reader() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0], 2)

    def test_explicit_id_can_remove_orphan_from_before_cleanup_tracking(self) -> None:
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 2}
            result = self.app.index_delete("item_legacy_orphan")
        self.assertEqual(result["item_ids"], ["item_legacy_orphan"])
        client.return_value.delete_items.assert_called_once_with(["item_legacy_orphan"])

    def test_local_cleanup_leaves_legacy_target_history_untouched(self) -> None:
        self._seed("item_removed")
        db = self.app.db
        db.remember_index_target("legacy", "item_removed")
        db.queue_index_cleanup("legacy", ["item_pending"])
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.side_effect = RuntimeError("index unavailable")
            self.app.delete_item("item_removed")
        self.assertEqual(db.pending_index_cleanup("sqlite:search.sqlite"), ["item_removed"])
        self.assertEqual(db.pending_index_cleanup("legacy"), ["item_pending"])
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            self.app.index()
            client.return_value.delete_items.assert_called_once_with(["item_removed"])
        self.assertEqual(db.pending_index_cleanup("sqlite:search.sqlite"), [])
        self.assertEqual(db.pending_index_cleanup("legacy"), ["item_pending"])
        self.assertEqual(db.get_index_generation("legacy", "item_removed"), 0)

    def test_delete_note_offline_is_retried_on_index(self) -> None:
        self._seed("item_note")
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.side_effect = RuntimeError("index unavailable")
            deleted = self.app.delete_note("item_note")
        self.assertEqual(deleted["notes"]["count"], 1)
        self.assertEqual(deleted["index_cleanup"]["status"], "failed")
        self.assertIsNone(self.app.db.get_normalized_note("item_note"))
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            self.app.index("item_note")
            first = client.return_value.delete_items.call_count
            self.app.index("item_note")
        self.assertEqual(first, 1)

    def test_note_and_item_cleanup_detach_only_the_affected_normalize_requests(self) -> None:
        store = self.app.normalizer.batch_store
        requests = []
        for item_id in ("manual", "rebuilt", "removed", "untouched"):
            self._seed(item_id)
            requests.append({
                "item_id": item_id,
                "custom_id": item_id,
                "input_hash": "abc",
                "output_path": str(item_paths(self.app.paths, item_id).normalized_dir / "structured_note.json"),
            })
        manifest = store.pending_dir() / "mixed.json"
        store.write_manifest(manifest, {"batch_id": "mixed", "items": requests})

        self.app.delete_note("manual")
        self.app.extract("rebuilt", force=True)
        deleted = self.app.delete_item("removed")

        self.assertEqual(deleted["note_cleanup"]["count"], 1)
        self.assertEqual(store.read_manifest(manifest)["items"], [requests[-1]])
        self.assertIsNotNone(self.app.db.get_normalized_note("untouched"))
        self.assertIsNone(self.app.db.get_item("removed"))
        for item_id in ("manual", "rebuilt"):
            paths = item_paths(self.app.paths, item_id)
            self.assertTrue((paths.raw_dir / "source.txt").exists())
            self.assertFalse((paths.normalized_dir / "structured_note.json").exists())
            self.assertIsNotNone(self.app.db.get_item(item_id))
            self.assertIsNone(self.app.db.get_normalized_note(item_id))
            self.assertIsNone(self.app.db.get_item_index_status(item_id))

    def test_first_extraction_without_old_outputs_does_not_queue_index_cleanup(self) -> None:
        self._seed("new_doc")
        self.app.db.delete_normalized_note("new_doc")
        paths = item_paths(self.app.paths, "new_doc")
        (paths.normalized_dir / "structured_note.json").unlink()
        with patch(INDEX_CLIENT) as client:
            result = self.app.extract("new_doc")[0]
        self.assertEqual(result["status"], "extracted")
        self.assertNotIn("index_cleanup", result)
        client.return_value.delete_items.assert_not_called()
        self.assertEqual(self.app.db.get_index_generation(self.app.index_service.cleanup_target, "new_doc"), 0)

    def _pending_batch(self, *item_ids: str) -> None:
        items = [
            {"item_id": item_id, "note_updated_at": NOW, "index_generation": 0, "document_count": 1}
            for item_id in item_ids
        ]
        documents = [
            {
                "item_id": item_id,
                "custom_id": item_id,
                "document_id": f"{item_id}::card::1",
                "payload": {"item_id": item_id},
            }
            for item_id in item_ids
        ]
        write_json(
            self.app.paths.tool_cache_dir / "index_batches" / "pending" / "batch_existing.json",
            {
                "schema_version": 3,
                "batch_id": "batch_existing",
                "embedding_space": EmbeddingSpace.from_settings(self.app.settings).metadata(),
                "index_target": {"backend": "sqlite", "index_uuid": INDEX_UUID},
                "items": items,
                "documents": documents,
            },
        )

    def _collect_batch(self, *item_ids: str) -> list[dict]:
        output = "\n".join(
            json.dumps(
                {
                    "custom_id": item_id,
                    "response": {
                        "status_code": 200,
                        "body": {"data": [{"embedding": [0.1] * self.app.settings.embedding_dimension}]},
                    },
                }
            )
            for item_id in item_ids
        )
        with (
            patch.object(
                self.app.index_service.embedding_client,
                "get_batch",
                return_value={"status": "completed", "output_file_id": "output"},
            ),
            patch.object(self.app.index_service.embedding_client, "download_file_text", return_value=output),
        ):
            return self.app.index(collect_only=True)

    def test_index_delete_invalidates_only_the_target_in_a_mixed_batch(self) -> None:
        self._seed("item_removed")
        self._seed("item_current")
        self._pending_batch("item_removed", "item_current")
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            client.return_value.get_current_index_uuid.return_value = INDEX_UUID
            self.app.index_delete("item_removed")
            collected = self._collect_batch("item_removed", "item_current")
        written = [doc.item_id for call in client.return_value.replace_item.call_args_list for doc in call.args[0]]
        self.assertEqual(written, ["item_current"])
        self.assertTrue(any(result.get("item_id") == "item_current" and result["status"] == "indexed" for result in collected))
        self.assertIsNone(self.app.db.get_item_index_status("item_removed"))
        self.assertIsNotNone(self.app.db.get_normalized_note("item_removed"))

    def test_index_delete_all_prevents_batch_from_recreating_the_index(self) -> None:
        self._seed("item_removed")
        self._pending_batch("item_removed")
        with patch(INDEX_CLIENT) as client:
            self.app.index_delete(delete_all=True)
            collected = self._collect_batch("item_removed")
        self.assertEqual(collected[0]["reason"], "index_invalidated")
        client.return_value.get_current_index_uuid.assert_not_called()
        client.return_value.delete_index.assert_called_once_with(ignore_missing=True)
        client.return_value.ensure_index.assert_not_called()
        client.return_value.replace_item.assert_not_called()
        self.assertIsNone(self.app.db.get_item_index_status("item_removed"))

    def test_force_extract_keeps_previous_files_note_and_index_if_document_processing_fails(self) -> None:
        self._seed("item_doc")
        paths = item_paths(self.app.paths, "item_doc")
        write_json(paths.extracted_dir / "source_text.json", {"old": True})
        with (
            patch.object(self.app.extractor.documents, "inspect", side_effect=ValueError("broken source")),
            patch(INDEX_CLIENT) as client,
        ):
            result = self.app.extract("item_doc", force=True)[0]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(json.loads((paths.extracted_dir / "source_text.json").read_text()), {"old": True})
        self.assertTrue((paths.normalized_dir / "structured_note.json").exists())
        self.assertIsNotNone(self.app.db.get_normalized_note("item_doc"))
        self.assertEqual(self.app.db.get_item("item_doc")["status"], "extracted")
        self.assertEqual(self.app.db.get_item_index_status("item_doc")["status"], "succeeded")
        client.return_value.delete_items.assert_not_called()

    def test_force_extract_keeps_committed_files_available_while_processing(self) -> None:
        self._seed("item_doc")
        paths = item_paths(self.app.paths, "item_doc")
        previous = paths.extracted_dir / "source_text.json"
        write_json(previous, {"old": True})
        original_inspect = self.app.extractor.documents.inspect

        def inspect(raw_path: Path):
            self.assertEqual(json.loads(previous.read_text()), {"old": True})
            self.assertTrue((paths.normalized_dir / "structured_note.json").exists())
            return original_inspect(raw_path)

        with (
            patch.object(self.app.extractor.documents, "inspect", side_effect=inspect),
            patch(INDEX_CLIENT) as client,
        ):
            client.return_value.delete_items.return_value = {"deleted": 1}
            result = self.app.extract("item_doc", force=True)[0]
        self.assertEqual(result["status"], "extracted")
        self.assertIn("First revision", (paths.extracted_dir / "source_text.txt").read_text())

    def _interrupt_force_extract(self, phase: str) -> None:
        source = """
import os
import sys
from pathlib import Path
from unittest.mock import patch

from personal_kb.app import KnowledgeBaseApp
from personal_kb.storage import write_json

root, phase = sys.argv[1:]
app = KnowledgeBaseApp(Path(root))
rename = Path.rename

def interrupt_rename(path, target):
    result = rename(path, target)
    if Path(target).name == "previous":
        os._exit(19)
    return result

if phase == "between_renames":
    with patch.object(Path, "rename", interrupt_rename):
        app.extract("item_doc", force=True)
elif phase == "before_note_invalidation":
    with patch.object(app.normalizer, "delete_notes", side_effect=lambda item_ids: os._exit(19)):
        app.extract("item_doc", force=True)
else:
    def interrupt_ready(path, payload):
        if path.name == "ready.json":
            os._exit(19)
        write_json(path, payload)

    pipeline = app.extractor.local_video.media
    transcript = {"model": "asr", "segments": [{
        "segment_index": 0,
        "start": 0,
        "end": 2,
        "text": "Interrupted transcript",
        "avg_logprob": None,
        "no_speech_prob": None,
        "compression_ratio": None,
    }]}
    with (
        patch.object(pipeline, "ensure_probe"),
        patch.object(pipeline.transcriber, "transcribe", return_value=transcript),
        patch("personal_kb.media_common.run_command"),
        patch("personal_kb.extract.write_json", side_effect=interrupt_ready),
    ):
        app.extract("item_video", force=True, visual=False)
"""
        process = subprocess.run(
            [sys.executable, "-c", source, str(self.root), phase],
            env={**os.environ, "PYTHONPATH": str(SRC)},
            capture_output=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(process.returncode, 19, process.stderr.decode())

    def test_next_extract_recovers_interruption_between_directory_renames(self) -> None:
        self._seed("item_doc")
        paths = item_paths(self.app.paths, "item_doc")
        write_json(paths.extracted_dir / "source_text.json", {"old": True})
        self._interrupt_force_extract("between_renames")
        self.assertTrue((paths.normalized_dir / "structured_note.json").is_file())
        self.assertEqual(self.app.index_service.pending_index_cleanup(), ["item_doc"])
        self.assertIsNone(self.app.db.get_item_index_status("item_doc"))
        with (
            patch.object(self.app.extractor.documents, "inspect", side_effect=AssertionError("re-extracted completed work")),
            patch(INDEX_CLIENT) as client,
        ):
            client.return_value.delete_items.return_value = {"deleted": 1}
            result = self.app.extract("item_doc")[0]
        self.assertEqual(result["reason"], "already_extracted")
        self.assertIn("First revision", (paths.extracted_dir / "source_text.txt").read_text())
        self.assertIsNone(self.app.db.get_normalized_note("item_doc"))
        for asset in self.app.db.get_assets("item_doc", "source_text_json"):
            self.assertTrue((self.root / asset["rel_path"]).is_file())
        client.return_value.delete_items.assert_called_once_with(["item_doc"])

    def test_next_cached_extract_finishes_interrupted_note_invalidation(self) -> None:
        self._seed("item_doc")
        paths = item_paths(self.app.paths, "item_doc")
        self._interrupt_force_extract("before_note_invalidation")
        self.assertIn("First revision", (paths.extracted_dir / "source_text.txt").read_text())
        self.assertTrue((paths.normalized_dir / "structured_note.json").is_file())
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            result = self.app.extract("item_doc")[0]
        self.assertEqual(result["reason"], "already_extracted")
        self.assertIsNone(self.app.db.get_normalized_note("item_doc"))
        self.assertFalse((paths.normalized_dir / "structured_note.json").exists())
        client.return_value.delete_items.assert_called_once_with(["item_doc"])

    def test_next_cached_extract_restores_db_after_interrupted_preparation(self) -> None:
        self._seed("item_video", source_type="local_video")
        paths = item_paths(self.app.paths, "item_video")
        video = paths.raw_dir / "video.mp4"
        video.write_bytes(b"example video")
        register_file_asset(
            self.app.db, root=self.root, item_id="item_video", asset_type="raw_video", path=video, metadata_json={},
        )
        transcript_path = paths.extracted_dir / "transcript.json"
        previous = {"model": "asr", "segments": [{"start": 0, "text": "Previous transcript"}]}
        write_json(transcript_path, previous)
        register_file_asset(
            self.app.db, root=self.root, item_id="item_video", asset_type="transcript_json",
            path=transcript_path, metadata_json={"kind": "transcript_json"},
        )
        item = self.app.db.get_item("item_video")
        pipeline = self.app.extractor.local_video.media
        pipeline.ensure_rendered_transcript_files(item, transcript_path)
        self.app.db.replace_transcript_segments(
            "item_video",
            [{
                "segment_id": "segment_previous",
                "item_id": "item_video",
                "segment_index": 0,
                "start_ms": 0,
                "end_ms": 1000,
                "text": "Previous transcript",
                "avg_logprob": -0.1,
                "no_speech_prob": 0,
                "compression_ratio": 1,
                "language": "en",
            }],
        )
        previous_assets = self.app.db.get_assets("item_video")
        previous_segments = self.app.db.load_transcript_segments("item_video")
        previous_note = self.app.db.get_normalized_note("item_video")

        self._interrupt_force_extract("before_ready")
        self.assertEqual(self.app.db.load_transcript_segments("item_video")[0]["text"], "Interrupted transcript")
        self.assertEqual(json.loads(transcript_path.read_text()), previous)
        with (
            patch.object(pipeline, "ensure_probe"),
            patch.object(pipeline.transcriber, "transcribe", side_effect=AssertionError("re-ran ASR")),
            patch(INDEX_CLIENT) as client,
        ):
            for _ in range(2):
                result = self.app.extract("item_video", visual=False)[0]
                self.assertEqual(result["reason"], "already_extracted")
                self.assertEqual(self.app.db.get_assets("item_video"), previous_assets)
                self.assertEqual(self.app.db.load_transcript_segments("item_video"), previous_segments)
                self.assertEqual(self.app.db.get_normalized_note("item_video"), previous_note)
        client.return_value.delete_items.assert_not_called()

    def test_successful_force_extract_publishes_new_files_even_if_index_unavailable(self) -> None:
        self._seed("item_doc")
        paths = item_paths(self.app.paths, "item_doc")
        write_json(paths.extracted_dir / "source_text.json", {"old": True})
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.side_effect = RuntimeError("index unavailable")
            result = self.app.extract("item_doc", force=True)[0]
        self.assertEqual(result["status"], "extracted")
        self.assertEqual(result["index_cleanup"]["status"], "failed")
        self.assertIn("First revision", (paths.extracted_dir / "source_text.txt").read_text())
        self.assertFalse((paths.normalized_dir / "structured_note.json").exists())
        self.assertIsNone(self.app.db.get_normalized_note("item_doc"))

        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            cached = self.app.extract("item_doc")[0]
        self.assertEqual(cached["reason"], "already_extracted")
        client.return_value.delete_items.assert_called_once_with(["item_doc"])

    def test_warm_media_cache_skips_staging_after_successful_asr_publishes_assets(self) -> None:
        self._seed("item_video", source_type="local_video")
        paths = item_paths(self.app.paths, "item_video")
        video = paths.raw_dir / "video.mp4"
        video.write_bytes(b"example video")
        register_file_asset(
            self.app.db, root=self.root, item_id="item_video", asset_type="raw_video", path=video, metadata_json={},
        )
        pipeline = self.app.extractor.local_video.media

        with (
            patch.object(pipeline, "ensure_probe"),
            patch.object(pipeline.transcriber, "transcribe", return_value={"model": "asr", "segments": []}) as asr,
            patch("personal_kb.media_common.run_command"),
            patch(INDEX_CLIENT) as client,
        ):
            client.return_value.delete_items.return_value = {"deleted": 1}
            self.assertEqual(self.app.extract("item_video", force=True, visual=False)[0]["status"], "transcribed")
            with patch("personal_kb.extract.shutil.copytree", side_effect=AssertionError("warm cache copied")):
                self.assertEqual(self.app.extract("item_video", visual=False)[0]["reason"], "already_extracted")
        asr.assert_called_once()
        for asset in self.app.db.get_assets("item_video"):
            self.assertTrue((self.root / asset["rel_path"]).is_file())
            self.assertNotIn(".extract-", asset["rel_path"])

    def test_media_extract_failure_after_asr_rolls_back_segments_and_assets(self) -> None:
        self._seed("item_video", source_type="local_video")
        paths = item_paths(self.app.paths, "item_video")
        video = paths.raw_dir / "video.mp4"
        video.write_bytes(b"example video")
        register_file_asset(
            self.app.db, root=self.root, item_id="item_video", asset_type="raw_video", path=video, metadata_json={},
        )
        transcript_path = paths.extracted_dir / "transcript.json"
        write_json(transcript_path, {"model": "asr", "segments": []})
        register_file_asset(
            self.app.db, root=self.root, item_id="item_video", asset_type="transcript_json",
            path=transcript_path, metadata_json={},
        )
        asr_segment = {
            "segment_index": 0,
            "text": "new transcript",
            "start": 0,
            "end": 1,
            "avg_logprob": None,
            "no_speech_prob": None,
            "compression_ratio": None,
        }
        self.app.db.replace_transcript_segments(
            "item_video",
            [{**asr_segment, "segment_id": "segment_previous", "item_id": "item_video",
              "start_ms": 0, "end_ms": 1000, "language": "en", "text": "previous transcript"}],
        )
        assets_before = self.app.db.get_assets("item_video")
        pipeline = self.app.extractor.local_video.media

        with (
            patch.object(pipeline, "ensure_probe"),
            patch.object(pipeline.transcriber, "transcribe", return_value={"model": "asr", "segments": [asr_segment]}),
            patch("personal_kb.media_common.run_command"),
            patch.object(self.app.extractor.visual, "ensure_ocr_artifacts", side_effect=RuntimeError("OCR failed")),
            patch(INDEX_CLIENT) as client,
        ):
            result = self.app.extract("item_video", force=True)[0]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.app.db.load_transcript_segments("item_video")[0]["text"], "previous transcript")
        self.assertEqual(self.app.db.get_assets("item_video"), assets_before)
        self.assertEqual(json.loads(transcript_path.read_text())["segments"], [])
        self.assertTrue((paths.normalized_dir / "structured_note.json").exists())
        client.return_value.delete_items.assert_not_called()

    def test_normal_extract_rebuilds_an_outdated_document_and_keeps_note_until_success(self) -> None:
        raw_path = self._seed("item_doc")
        paths = item_paths(self.app.paths, "item_doc")
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            self.assertEqual(self.app.extract("item_doc", force=True)[0]["status"], "extracted")
        note_path = paths.normalized_dir / "structured_note.json"
        write_json(note_path, {"old_note": True})
        raw_path.write_text("Second revision", encoding="utf-8")
        with (
            patch.object(self.app.extractor.documents, "inspect", side_effect=ValueError("broken source")),
            patch(INDEX_CLIENT) as client,
        ):
            result = self.app.extract("item_doc")[0]
        self.assertEqual(result["status"], "failed")
        self.assertIn("First revision", (paths.extracted_dir / "source_text.txt").read_text())
        self.assertTrue(note_path.exists())
        client.return_value.delete_items.assert_not_called()
        with patch(INDEX_CLIENT) as client:
            client.return_value.delete_items.return_value = {"deleted": 1}
            result = self.app.extract("item_doc")[0]
        self.assertEqual(result["status"], "extracted")
        self.assertIn("Second revision", (paths.extracted_dir / "source_text.txt").read_text())
        self.assertFalse(note_path.exists())


if __name__ == "__main__":
    unittest.main()
