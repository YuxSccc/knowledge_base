from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.config import AppPaths, Settings
from personal_kb.db import Database
from personal_kb.normalize import (
    NormalizationService,
    PROMPT_PLACEHOLDER,
    _sanitize_source_text_for_prompt,
    extract_json_object,
)
from personal_kb.storage import item_paths, stable_id


class NormalizeBatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        (self.root / "prompt").write_text(
            f"你是结构化整理器。\n{PROMPT_PLACEHOLDER}\n请输出 JSON。",
            encoding="utf-8",
        )
        self.paths = AppPaths.from_root(self.root)
        self.paths.ensure()
        self.settings = Settings(
            bbdown_path=None,
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
            asr_model="turbo",
            asr_device="cpu",
            asr_compute_type="float16",
            asr_beam_size=5,
            asr_vad_filter=True,
            sparse_timestamp_seconds=30,
            llm_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            llm_api_key="test-key",
            llm_model="qwen3.5-plus",
            llm_temperature=0.0,
            llm_timeout_seconds=30,
            llm_batch_completion_window="24h",
            llm_debug_prompt="",
            zsxq_access_token="",
            zsxq_user_agent="",
            embedding_model="Qwen/Qwen3-Embedding-0.6B",
            embedding_device="cpu",
            embedding_query_instruction="query: ",
            embedding_document_instruction="document: ",
            qdrant_collection="kb_units",
            default_search_months=3,
        )
        self.db = Database(self.paths.meta_db)
        self.service = NormalizationService(root=self.root, paths=self.paths, settings=self.settings, db=self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tempdir.cleanup()

    def _create_item(self, item_id: str, *, title: str = "测试条目") -> dict[str, object]:
        now = "2026-03-29T10:00:00+08:00"
        item = {
            "item_id": item_id,
            "source_type": "bilibili_video",
            "canonical_key": f"bilibili:{item_id}",
            "source_url": f"https://example.com/{item_id}",
            "title": title,
            "creator_id": None,
            "source_published_at": now,
            "source_published_at_raw": now,
            "source_timezone": "+08:00",
            "ingested_at": now,
            "group_key": None,
            "group_title": None,
            "sequence_no": 1,
            "variant_label": None,
            "source_native": {},
            "status": "extracted",
            "updated_at": now,
        }
        self.db.upsert_item(item)
        paths = item_paths(self.paths, item_id)
        paths.ensure()
        (paths.extracted_dir / "transcript_sparse.md").write_text(
            "# Transcript\n\n[00:00:00] 这是用于测试 normalize 的正文。",
            encoding="utf-8",
        )
        loaded = self.db.get_item(item_id)
        assert loaded is not None
        return loaded

    def _write_pending_manifest(self, batch_id: str, items: list[dict[str, object]]) -> Path:
        batch_root = self.service._batch_root()
        request_file = batch_root / f"{batch_id}.jsonl"
        request_file.write_text("", encoding="utf-8")
        manifest_path = batch_root / f"{batch_id}.json"
        manifest = {
            "batch_id": batch_id,
            "request_file": str(request_file),
            "input_file_id": f"file_{batch_id}",
            "submitted_at": "2026-03-29T10:00:00+08:00",
            "model": self.settings.llm_model,
            "status": "submitted",
            "items": [{"item_id": str(item["item_id"]), "title": str(item["title"])} for item in items],
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        for item in items:
            item_id = str(item["item_id"])
            self.db.upsert_normalized_note(
                {
                    "note_id": stable_id("note", item_id),
                    "item_id": item_id,
                    "provider": "dashscope_batch_file",
                    "model_name": self.settings.llm_model,
                    "status": "submitted",
                    "note_json": {"batch_id": batch_id},
                    "generated_at": "2026-03-29T10:00:00+08:00",
                    "updated_at": "2026-03-29T10:00:00+08:00",
                    "error_text": None,
                }
            )
        return manifest_path

    @staticmethod
    def _fake_canonicalize(parsed: dict[str, object], *, item: dict[str, object], generated_at: str) -> dict[str, object]:
        return {
            "content_modes": [],
            "time_sensitivity": "未知",
            "summary_bullets": parsed.get("summary_bullets", []),
            "knowledge_points": [],
            "theses": [],
            "methods": [],
            "predictions": [],
            "watch_items": [],
            "risks": [],
            "key_facts": [],
            "quality_flags": [],
            "_test_item_id": str(item["item_id"]),
            "_generated_at": generated_at,
        }

    def test_build_prompt_request_sanitizes_source_double_quotes(self) -> None:
        item = self._create_item("item_sanitize_quotes")
        paths = item_paths(self.paths, "item_sanitize_quotes")
        raw_source = '# Transcript\n\n[00:00:00] 他说 "If...Then" 和 "1+6+N"。'
        paths.extracted_dir.joinpath("transcript_sparse.md").write_text(raw_source, encoding="utf-8")

        prompt_text, prompt_meta = self.service._build_prompt_request(item)

        self.assertIn("他说 'If...Then' 和 '1+6+N'。", prompt_text)
        self.assertNotIn('"If...Then"', prompt_text)
        self.assertEqual(prompt_meta["input_chars"], len(_sanitize_source_text_for_prompt(raw_source)))

    def test_batch_submit_creates_manifest_and_submitted_note(self) -> None:
        item = self._create_item("item_batch_submit")
        with (
            patch.object(self.service, "_upload_batch_file", return_value="file_batch_input") as upload_mock,
            patch.object(self.service, "_create_batch", return_value={"id": "batch_submit_1", "status": "validating"}) as create_mock,
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "submitted")
        self.assertEqual(results[0]["batch_id"], "batch_submit_1")
        upload_mock.assert_called_once()
        create_mock.assert_called_once_with("file_batch_input")

        manifest_path = self.service._batch_root() / "batchreq_0fc4056533b751c3fb1768af.json"
        manifests = list(self.service._batch_root().glob("*.json"))
        self.assertEqual(len(manifests), 1)
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        self.assertEqual(manifest["batch_id"], "batch_submit_1")
        request_file = Path(manifest["request_file"])
        request_payload = json.loads(request_file.read_text(encoding="utf-8").strip())
        self.assertEqual(request_payload["custom_id"], "item_batch_submit")
        self.assertIn("这是用于测试 normalize 的正文", request_payload["body"]["messages"][0]["content"])

        note = self.db.get_normalized_note("item_batch_submit")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "submitted")
        self.assertEqual(note["provider"], "dashscope_batch_file")
        self.assertEqual(note["note_json"]["batch_id"], "batch_submit_1")

    def test_collect_batch_updates_keeps_in_progress_manifest(self) -> None:
        item = self._create_item("item_in_progress")
        manifest_path = self._write_pending_manifest("batch_in_progress_1", [item])
        batch_payload = {
            "id": "batch_in_progress_1",
            "status": "in_progress",
            "request_counts": {"total": 1, "completed": 0, "failed": 0},
        }

        with patch.object(self.service, "_get_batch", return_value=batch_payload):
            results = self.service._collect_batch_updates()

        self.assertEqual(results, [])
        self.assertTrue(manifest_path.exists())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "in_progress")
        pending_map = self.service._pending_item_batches()
        self.assertIn("item_in_progress", pending_map)
        note = self.db.get_normalized_note("item_in_progress")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "submitted")

    def test_batch_rerun_returns_pending_batch_without_resubmitting(self) -> None:
        item = self._create_item("item_pending_rerun")
        self._write_pending_manifest("batch_pending_rerun", [item])
        batch_payload = {
            "id": "batch_pending_rerun",
            "status": "in_progress",
            "request_counts": {"total": 1, "completed": 0, "failed": 0},
        }

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_submit_batch") as submit_mock,
        ):
            results = self.service.normalize_items([item], use_batch=True)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "submitted")
        self.assertEqual(results[0]["reason"], "pending_batch")
        self.assertEqual(results[0]["batch_id"], "batch_pending_rerun")
        submit_mock.assert_not_called()
        self.assertIn("item_pending_rerun", self.service._pending_item_batches())

    def test_completed_batch_writes_outputs_and_moves_manifest(self) -> None:
        item = self._create_item("item_completed")
        manifest_path = self._write_pending_manifest("batch_completed_1", [item])
        batch_payload = {
            "id": "batch_completed_1",
            "status": "completed",
            "output_file_id": "file_output_1",
            "error_file_id": None,
        }
        output_text = json.dumps(
            {
                "custom_id": "item_completed",
                "response": {
                    "body": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps({"summary_bullets": ["批量完成后成功写入"]}, ensure_ascii=False)
                                }
                            }
                        ]
                    }
                },
            },
            ensure_ascii=False,
        )

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_download_file_text", return_value=output_text),
            patch("personal_kb.normalize.canonicalize_structured_note", side_effect=self._fake_canonicalize),
        ):
            results = self.service._collect_batch_updates()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "normalized")
        paths = item_paths(self.paths, "item_completed")
        structured = json.loads((paths.normalized_dir / "structured_note.json").read_text(encoding="utf-8"))
        raw = json.loads((paths.normalized_dir / "raw_model_output.json").read_text(encoding="utf-8"))
        self.assertEqual(structured["summary_bullets"], ["批量完成后成功写入"])
        self.assertEqual(raw["batch_id"], "batch_completed_1")
        note = self.db.get_normalized_note("item_completed")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "succeeded")
        self.assertFalse(manifest_path.exists())
        self.assertTrue(self.service._completed_manifest_path(manifest_path.name).exists())

    def test_completed_batch_marks_error_file_items_failed(self) -> None:
        item_ok = self._create_item("item_completed_ok")
        item_fail = self._create_item("item_completed_fail")
        self._write_pending_manifest("batch_completed_mixed", [item_ok, item_fail])
        batch_payload = {
            "id": "batch_completed_mixed",
            "status": "completed",
            "output_file_id": "file_output_ok",
            "error_file_id": "file_output_error",
        }
        success_text = json.dumps(
            {
                "custom_id": "item_completed_ok",
                "response": {
                    "body": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps({"summary_bullets": ["成功结果"]}, ensure_ascii=False)
                                }
                            }
                        ]
                    }
                },
            },
            ensure_ascii=False,
        )
        error_text = json.dumps(
            {
                "custom_id": "item_completed_fail",
                "error": {"message": "remote model rejected request"},
            },
            ensure_ascii=False,
        )

        def download_side_effect(file_id: str) -> str:
            if file_id == "file_output_ok":
                return success_text
            if file_id == "file_output_error":
                return error_text
            raise AssertionError(f"unexpected file id {file_id}")

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_download_file_text", side_effect=download_side_effect),
            patch("personal_kb.normalize.canonicalize_structured_note", side_effect=self._fake_canonicalize),
        ):
            results = self.service._collect_batch_updates()

        statuses = {row["item_id"]: row["status"] for row in results}
        self.assertEqual(statuses["item_completed_ok"], "normalized")
        self.assertEqual(statuses["item_completed_fail"], "failed")
        ok_note = self.db.get_normalized_note("item_completed_ok")
        fail_note = self.db.get_normalized_note("item_completed_fail")
        self.assertIsNotNone(ok_note)
        self.assertIsNotNone(fail_note)
        assert ok_note is not None and fail_note is not None
        self.assertEqual(ok_note["status"], "succeeded")
        self.assertEqual(fail_note["status"], "failed")
        self.assertIn("remote model rejected request", fail_note["error_text"])

    def test_failed_batch_marks_items_failed(self) -> None:
        item = self._create_item("item_batch_failed")
        manifest_path = self._write_pending_manifest("batch_failed_1", [item])
        batch_payload = {
            "id": "batch_failed_1",
            "status": "failed",
            "errors": {"message": "provider batch failed"},
        }

        with patch.object(self.service, "_get_batch", return_value=batch_payload):
            results = self.service._collect_batch_updates()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "failed")
        note = self.db.get_normalized_note("item_batch_failed")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "failed")
        self.assertIn("provider batch failed", note["error_text"])
        self.assertFalse(manifest_path.exists())
        self.assertTrue(self.service._completed_manifest_path(manifest_path.name).exists())

    def test_sync_normalize_abandons_pending_batch_and_keeps_sync_result(self) -> None:
        item = self._create_item("item_sync_wins")
        self._write_pending_manifest("batch_sync_old", [item])
        batch_payload = {
            "id": "batch_sync_old",
            "status": "in_progress",
            "request_counts": {"total": 1, "completed": 0, "failed": 0},
        }
        sync_payload = {
            "id": "chatcmpl_sync_1",
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"summary_bullets": ["同步结果优先生效"]}, ensure_ascii=False)
                    }
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 12, "total_tokens": 22},
        }

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_chat_completion", return_value=sync_payload),
            patch("personal_kb.normalize.canonicalize_structured_note", side_effect=self._fake_canonicalize),
        ):
            results = self.service.normalize_items([item], use_batch=False)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "normalized")
        self.assertEqual(self.service._pending_item_batches(), {})
        note = self.db.get_normalized_note("item_sync_wins")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "succeeded")
        self.assertEqual(note["provider"], "openai_compatible_chat")

        with patch.object(self.service, "_get_batch") as get_batch_mock:
            follow_up = self.service._collect_batch_updates()
        self.assertEqual(follow_up, [])
        get_batch_mock.assert_not_called()

    def test_sync_normalize_recovers_existing_local_note_without_remote_call(self) -> None:
        item = self._create_item("item_local_recover")
        paths = item_paths(self.paths, str(item["item_id"]))
        paths.ensure()
        structured = self._fake_canonicalize(
            {"summary_bullets": ["本地文件已写入"]},
            item=item,
            generated_at="2026-03-29T11:00:00+08:00",
        )
        (paths.normalized_dir / "structured_note.json").write_text(
            json.dumps(structured, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        batch_payload = {
            "id": "batch_pending_for_local",
            "status": "in_progress",
            "request_counts": {"total": 1, "completed": 0, "failed": 0},
        }

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_chat_completion") as chat_mock,
        ):
            results = self.service.normalize_items([item], use_batch=False)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "recovered")
        chat_mock.assert_not_called()
        note = self.db.get_normalized_note("item_local_recover")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "succeeded")
        self.assertEqual(note["provider"], "local_recovery")
        raw = json.loads((paths.normalized_dir / "raw_model_output.json").read_text(encoding="utf-8"))
        self.assertTrue(raw["recovered_from_disk"])

    def test_sync_normalize_recovery_removes_pending_batch_manifest(self) -> None:
        item = self._create_item("item_local_recover_with_pending")
        self._write_pending_manifest("batch_pending_for_local", [item])
        paths = item_paths(self.paths, str(item["item_id"]))
        paths.ensure()
        structured = self._fake_canonicalize(
            {"summary_bullets": ["本地优先，不再继续拉远端"]},
            item=item,
            generated_at="2026-03-29T11:05:00+08:00",
        )
        (paths.normalized_dir / "structured_note.json").write_text(
            json.dumps(structured, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        batch_payload = {
            "id": "batch_pending_for_local",
            "status": "in_progress",
            "request_counts": {"total": 1, "completed": 0, "failed": 0},
        }

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_chat_completion") as chat_mock,
        ):
            results = self.service.normalize_items([item], use_batch=False)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "recovered")
        chat_mock.assert_not_called()
        self.assertEqual(self.service._pending_item_batches(), {})

        with patch.object(self.service, "_get_batch") as get_batch_mock:
            follow_up = self.service._collect_batch_updates()
        self.assertEqual(follow_up, [])
        get_batch_mock.assert_not_called()

    def test_sync_normalize_failed_json_still_persists_raw_output(self) -> None:
        item = self._create_item("item_sync_bad_json")
        bad_payload = {
            "id": "chatcmpl_bad_json",
            "choices": [
                {
                    "message": {
                        "content": '{"summary_bullets":["a"],"theses":[{"statement":"broken"}'
                    }
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }

        with patch.object(self.service, "_chat_completion", return_value=bad_payload):
            results = self.service.normalize_items([item], use_batch=False)

        assert results is not None
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "failed")
        note = self.db.get_normalized_note("item_sync_bad_json")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "failed")
        paths = item_paths(self.paths, "item_sync_bad_json")
        self.assertFalse((paths.normalized_dir / "structured_note.json").exists())
        raw_path = paths.normalized_dir / "raw_model_output.json"
        self.assertTrue(raw_path.exists())
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["provider"], "openai_compatible_chat")
        self.assertIn("Expecting", raw["error"])
        self.assertEqual(raw["response_payload"]["id"], "chatcmpl_bad_json")

    def test_completed_batch_maps_multiple_items_by_custom_id_out_of_order(self) -> None:
        item_a = self._create_item("item_batch_multi_a", title="A")
        item_b = self._create_item("item_batch_multi_b", title="B")
        manifest_path = self._write_pending_manifest("batch_completed_multi", [item_a, item_b])
        batch_payload = {
            "id": "batch_completed_multi",
            "status": "completed",
            "output_file_id": "file_output_multi",
            "error_file_id": None,
        }
        output_lines = [
            {
                "custom_id": "item_batch_multi_b",
                "response": {
                    "body": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps({"summary_bullets": ["先返回 B"]}, ensure_ascii=False)
                                }
                            }
                        ]
                    }
                },
            },
            {
                "custom_id": "item_batch_multi_a",
                "response": {
                    "body": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps({"summary_bullets": ["后返回 A"]}, ensure_ascii=False)
                                }
                            }
                        ]
                    }
                },
            },
        ]

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(
                self.service,
                "_download_file_text",
                return_value="\n".join(json.dumps(line, ensure_ascii=False) for line in output_lines),
            ),
            patch("personal_kb.normalize.canonicalize_structured_note", side_effect=self._fake_canonicalize),
        ):
            results = self.service._collect_batch_updates()

        self.assertEqual(len(results), 2)
        structured_a = json.loads(
            (item_paths(self.paths, "item_batch_multi_a").normalized_dir / "structured_note.json").read_text(encoding="utf-8")
        )
        structured_b = json.loads(
            (item_paths(self.paths, "item_batch_multi_b").normalized_dir / "structured_note.json").read_text(encoding="utf-8")
        )
        self.assertEqual(structured_a["summary_bullets"], ["后返回 A"])
        self.assertEqual(structured_b["summary_bullets"], ["先返回 B"])
        self.assertFalse(manifest_path.exists())

    def test_completed_batch_collect_is_idempotent_on_second_run(self) -> None:
        item = self._create_item("item_completed_idempotent")
        self._write_pending_manifest("batch_completed_idempotent", [item])
        batch_payload = {
            "id": "batch_completed_idempotent",
            "status": "completed",
            "output_file_id": "file_output_once",
            "error_file_id": None,
        }
        output_text = json.dumps(
            {
                "custom_id": "item_completed_idempotent",
                "response": {
                    "body": {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps({"summary_bullets": ["第一次收割成功"]}, ensure_ascii=False)
                                }
                            }
                        ]
                    }
                },
            },
            ensure_ascii=False,
        )

        with (
            patch.object(self.service, "_get_batch", return_value=batch_payload),
            patch.object(self.service, "_download_file_text", return_value=output_text),
            patch("personal_kb.normalize.canonicalize_structured_note", side_effect=self._fake_canonicalize),
        ):
            first = self.service._collect_batch_updates()

        self.assertEqual(len(first), 1)
        with patch.object(self.service, "_get_batch") as get_batch_mock:
            second = self.service._collect_batch_updates()
        self.assertEqual(second, [])
        get_batch_mock.assert_not_called()

    def test_extract_json_object_repairs_unescaped_quotes_and_control_chars(self) -> None:
        text = (
            '{\n'
            '  "summary_bullets": [\n'
            '    "战略纠偏措施：组织架构从"1+6+N"拆分回归大电商集群\\n集中化管理。"\n'
            "  ]\n"
            "}"
        )
        parsed = extract_json_object(text)
        self.assertEqual(
            parsed["summary_bullets"][0],
            "战略纠偏措施：组织架构从'1+6+N'拆分回归大电商集群\n集中化管理。",
        )

    def test_normalize_recovers_from_failed_raw_output_before_remote_call(self) -> None:
        item = self._create_item("item_failed_raw_recover")
        generated_at = "2026-03-29T10:00:00+08:00"
        self.db.upsert_normalized_note(
            {
                "note_id": stable_id("note", "item_failed_raw_recover"),
                "item_id": "item_failed_raw_recover",
                "provider": "openai_compatible",
                "model_name": self.settings.llm_model,
                "status": "failed",
                "note_json": {},
                "generated_at": generated_at,
                "updated_at": generated_at,
                "error_text": "Expecting ',' delimiter",
            }
        )
        raw_payload = {
            "provider": "openai_compatible_chat",
            "model": self.settings.llm_model,
            "generated_at": generated_at,
            "response_payload": {
                "choices": [
                    {
                        "message": {
                            "content": '{\n  "summary_bullets": ["基于"If...Then"反应式交易。"]\n}'
                        }
                    }
                ]
            },
        }
        paths = item_paths(self.paths, "item_failed_raw_recover")
        paths.ensure()
        (paths.normalized_dir / "raw_model_output.json").write_text(
            json.dumps(raw_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with patch.object(self.service, "_chat_completion") as chat_mock, patch(
            "personal_kb.normalize.canonicalize_structured_note",
            side_effect=self._fake_canonicalize,
        ):
            results = self.service.normalize_items([item], use_batch=False)

        chat_mock.assert_not_called()
        self.assertEqual(results[0]["status"], "recovered")
        self.assertEqual(results[0]["reason"], "existing_failed_raw_output")
        note = self.db.get_normalized_note("item_failed_raw_recover")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["status"], "succeeded")
        structured = json.loads((paths.normalized_dir / "structured_note.json").read_text(encoding="utf-8"))
        self.assertEqual(structured["summary_bullets"], ["基于'If...Then'反应式交易。"])


if __name__ == "__main__":
    unittest.main()
