from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx

from .config import AppPaths, Settings
from .db import Database
from .llm_payloads import build_chat_completion_payload
from .normalization.backends import model_stage
from .storage import item_paths, rel_path, sha256_file, write_json
from .utils import format_hms, utc_now_iso

VIDEO_SOURCE_TYPES = {"bilibili_video", "xiaohongshu_live_replay", "tencent_meeting_recording", "youtube_video"}
VISUAL_SELECT_STAGE = "visual_select"
VISUAL_RECOGNIZE_STAGE = "visual_recognize"
SHOWINFO_TIME_RE = re.compile(r"pts_time:(?P<time>[0-9.]+)")
COUNTABLE_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
NUMBER_RE = re.compile(r"(?:\d+(?:\.\d+)?%?|\d+(?:,\d{3})+(?:\.\d+)?)")
PROMPT_TOKEN_CHAR_RATIO = 1.8


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class VideoVisualExtractionService:
    def __init__(self, *, root: Path, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.root = root
        self.paths = paths
        self.settings = settings
        self.db = db

    def ensure_visual_notes(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        if not self.settings.visual_enabled:
            return {"status": "skipped_disabled", "vision_notes_path": None}
        if str(item.get("source_type") or "") not in VIDEO_SOURCE_TYPES:
            return {"status": "skipped_no_video", "vision_notes_path": None}
        video_path = self._raw_video_path(item_id)
        if video_path is None:
            return {"status": "skipped_no_raw_video", "vision_notes_path": None}

        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        visual_dir.mkdir(parents=True, exist_ok=True)
        source_hash = sha256_file(video_path)
        manifest_path = visual_dir / "scene_frames_manifest.json"
        notes_path = visual_dir / "vision_notes.md"
        cost_path = visual_dir / "visual_cost.json"
        if notes_path.exists() and manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                manifest = {}
            if manifest.get("source_sha256") == source_hash:
                return {"status": "succeeded", "vision_notes_path": str(notes_path), "cached": True}

        ocr_state = self._load_current_ocr_rows(video_path=video_path, visual_dir=visual_dir)
        if not ocr_state["ready"]:
            return {
                "status": ocr_state["status"],
                "vision_notes_path": None,
                "error": ocr_state.get("error"),
            }
        rows = list(ocr_state["rows"])
        if not rows:
            self._write_empty_visual_notes(visual_dir, status="no_candidate_frames")
            return {"status": "no_candidate_frames", "vision_notes_path": str(notes_path), "cached": False}
        with model_stage("openai_compatible_chat", self.settings.visual_frame_selection_model):
            selection, selection_usage = self._select_frames(item=item, rows=rows)
        selection["selected"] = self._resolve_selected_frames(item_id=item_id, selected=selection.get("selected") or [])
        write_json(visual_dir / "frame_selection.json", selection)
        if not selection["selected"]:
            self._write_empty_visual_notes(visual_dir, status="no_resolved_selected_frames")
            return {"status": "no_resolved_selected_frames", "vision_notes_path": str(notes_path), "cached": False}
        with model_stage("openai_compatible_chat", self.settings.visual_vision_model):
            outputs, vision_usage = self._recognize_selected_frames(selection.get("selected") or [])
        write_json(visual_dir / "vision_notes.json", {"outputs": outputs})
        notes = self._render_vision_notes(outputs)
        notes_path.write_text(notes, encoding="utf-8")
        write_json(
            cost_path,
            {
                "generated_at": utc_now_iso(),
                "frame_selection": {"model": self.settings.visual_frame_selection_model, "usage": selection_usage},
                "vision": {"model": self.settings.visual_vision_model, "usage": vision_usage},
                "total": _sum_usage([selection_usage, vision_usage]),
            },
        )
        return {"status": "succeeded", "vision_notes_path": str(notes_path), "cached": False}

    def cached_ocr_artifacts(self, item_id: str, video_path: Path) -> dict[str, Any] | None:
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        state = self._load_current_ocr_rows(video_path=video_path, visual_dir=visual_dir)
        if not state["ready"] or not self._ocr_frames_exist(state["rows"]):
            return None
        return self._ocr_result(item_id, visual_dir, state["rows"], state["manifest"], cached=True)

    def ensure_ocr_artifacts(
        self, item: dict[str, Any], *, force: bool = False, extracted_dir: Path | None = None
    ) -> dict[str, Any]:
        """Prepare local visual extraction artifacts without calling any LLM.

        This is the raw->extracted phase for video visuals: scene frame
        extraction plus OCR. Frame selection and visual recognition remain
        normalize stages so they can run through batch file requests.
        """
        item_id = str(item["item_id"])
        if not self.settings.visual_enabled:
            return {"status": "skipped_disabled", "item_id": item_id}
        if str(item.get("source_type") or "") not in VIDEO_SOURCE_TYPES:
            return {"status": "skipped_no_video", "item_id": item_id}
        video_path = self._raw_video_path(item_id)
        if video_path is None:
            return {"status": "skipped_no_raw_video", "item_id": item_id}

        published_dir = item_paths(self.paths, item_id).extracted_dir
        visual_dir = (extracted_dir or published_dir) / "visual"
        visual_dir.mkdir(parents=True, exist_ok=True)
        if force:
            for stale_name in [
                "scene_frames_manifest.json",
                "ocr.json",
                "frame_selection.json",
                "vision_notes.json",
                "vision_notes.md",
                "visual_cost.json",
                "frame_selection_shards_manifest.json",
                "vision_recognition_manifest.json",
            ]:
                (visual_dir / stale_name).unlink(missing_ok=True)
            for stale_dir in ["scene_frames", "frame_selection_shards", "vision_outputs"]:
                target = visual_dir / stale_dir
                if target.exists():
                    shutil.rmtree(target)

        rows, was_cached = self._ensure_ocr_artifacts(item=item, video_path=video_path, visual_dir=visual_dir)
        ocr_path = visual_dir / "ocr.json"
        manifest_path = visual_dir / "scene_frames_manifest.json"
        if extracted_dir is not None:
            published_frames = published_dir / "visual" / "scene_frames"
            published_rows = [
                {**row, "path": rel_path(self.root, published_frames / Path(row["path"]).name)}
                for row in rows
            ]
            if published_rows != rows:
                payload = json.loads(ocr_path.read_text(encoding="utf-8"))
                write_json(ocr_path, {**payload, "rows": published_rows})
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                manifest = {}
        return self._ocr_result(item_id, published_dir / "visual", rows, manifest, cached=was_cached)

    def _ocr_result(
        self,
        item_id: str,
        visual_dir: Path,
        rows: list[dict[str, Any]],
        manifest: dict[str, Any],
        *,
        cached: bool,
    ) -> dict[str, Any]:
        return {
            "status": "ocr_ready",
            "item_id": item_id,
            "path": str(visual_dir / "ocr.json"),
            "frame_count": len(rows),
            "candidate_frame_count": int(manifest.get("frame_count") or len(rows)),
            "duration_seconds": manifest.get("duration_seconds"),
            "threshold": manifest.get("threshold"),
            "cached": cached,
        }

    def _ocr_frames_exist(self, rows: list[dict[str, Any]]) -> bool:
        return all(
            isinstance(row, dict) and row.get("path") and (self.root / str(row["path"])).is_file()
            for row in rows
        )

    def batch_state(self, item: dict[str, Any]) -> dict[str, Any]:
        item_id = str(item["item_id"])
        if not self.settings.visual_enabled:
            return {"ready": True, "status": "skipped_disabled", "requests": []}
        if str(item.get("source_type") or "") not in VIDEO_SOURCE_TYPES:
            return {"ready": True, "status": "skipped_no_video", "requests": []}
        video_path = self._raw_video_path(item_id)
        if video_path is None:
            return {"ready": True, "status": "skipped_no_raw_video", "requests": []}

        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        visual_dir.mkdir(parents=True, exist_ok=True)
        notes_path = visual_dir / "vision_notes.md"
        if self._is_cache_current(video_path=video_path, visual_dir=visual_dir) and notes_path.exists():
            return {"ready": True, "status": "succeeded", "path": str(notes_path), "requests": []}

        ocr_state = self._load_current_ocr_rows(video_path=video_path, visual_dir=visual_dir)
        if not ocr_state["ready"]:
            return {
                "ready": False,
                "status": ocr_state["status"],
                "stage": "visual_extract",
                "requests": [],
                "error": ocr_state.get("error"),
            }
        rows = list(ocr_state["rows"])
        if not rows:
            self._write_empty_visual_notes(visual_dir, status="no_candidate_frames")
            return {"ready": True, "status": "no_candidate_frames", "path": str(notes_path), "requests": []}

        selection_path = visual_dir / "frame_selection.json"
        if not selection_path.exists():
            requests = self.build_frame_selection_batch_requests(item=item, rows=rows)
            if not requests:
                if self.finalize_frame_selection_if_ready(item_id):
                    return self.batch_state(item)
            return {"ready": False, "status": VISUAL_SELECT_STAGE, "stage": VISUAL_SELECT_STAGE, "requests": requests}

        selection_payload = json.loads(selection_path.read_text(encoding="utf-8")) if selection_path.exists() else {}
        selected = selection_payload.get("selected") or []
        selected = self._resolve_selected_frames(item_id=item_id, selected=selected)
        if not selected:
            self._write_empty_visual_notes(visual_dir, status="no_resolved_selected_frames")
            return {"ready": True, "status": "no_resolved_selected_frames", "path": str(notes_path), "requests": []}
        selection_payload["selected"] = selected
        selection_payload["updated_at"] = utc_now_iso()
        write_json(selection_path, selection_payload)

        if not notes_path.exists():
            requests = self.build_vision_recognition_batch_requests(item=item, selected=selected)
            if not requests:
                if self.finalize_vision_notes_if_ready(item_id):
                    return self.batch_state(item)
            return {"ready": False, "status": VISUAL_RECOGNIZE_STAGE, "stage": VISUAL_RECOGNIZE_STAGE, "requests": requests}

        return {"ready": True, "status": "succeeded", "path": str(notes_path), "requests": []}

    def build_frame_selection_batch_requests(self, *, item: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        item_id = str(item["item_id"])
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        frames = [_compact_frame(row) for row in rows]
        summary = self._ocr_summary(item, Path(""), {"frame_count": len(rows)}, rows)
        shards = _build_shards(frames=frames, ocr_summary=summary, target_prompt_tokens=self.settings.visual_target_prompt_tokens)
        shard_dir = visual_dir / "frame_selection_shards"
        shard_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "stage": VISUAL_SELECT_STAGE,
            "item_id": item_id,
            "model": self.settings.visual_frame_selection_model,
            "shard_count": len(shards),
            "updated_at": utc_now_iso(),
            "shards": [],
        }
        requests: list[dict[str, Any]] = []
        for shard in shards:
            budget = _compute_shard_select_budget(
                estimated_prompt_tokens=shard["estimated_prompt_tokens"],
                select_budget_tokens=self.settings.visual_target_prompt_tokens,
                max_select_per_full_budget=self.settings.visual_max_select_per_full_budget,
                min_select_per_shard=2,
            )
            prompt = _build_selection_prompt(summary=summary, frames=shard["frames"], max_select=budget, shard=shard, shard_count=len(shards))
            output_path = shard_dir / f"shard_{int(shard['index']):04d}.json"
            manifest["shards"].append(
                {
                    "index": int(shard["index"]),
                    "output_path": str(output_path),
                    "estimated_prompt_tokens": shard["estimated_prompt_tokens"],
                    "max_select": budget,
                }
            )
            if output_path.exists():
                continue
            requests.append(
                {
                    "custom_id": f"{item_id}::{VISUAL_SELECT_STAGE}::{int(shard['index']):04d}",
                    "item_id": item_id,
                    "title": str(item.get("title") or ""),
                    "stage": VISUAL_SELECT_STAGE,
                    "model": self.settings.visual_frame_selection_model,
                    "prompt_text": prompt,
                    "input_hash": _sha256_text(prompt),
                    "output_path": output_path,
                    "prompt_meta": {
                        "stage": VISUAL_SELECT_STAGE,
                        "shard_index": int(shard["index"]),
                        "shard_count": len(shards),
                        "estimated_prompt_tokens": shard["estimated_prompt_tokens"],
                        "max_select": budget,
                    },
                }
            )
        write_json(visual_dir / "frame_selection_shards_manifest.json", manifest)
        return requests

    def build_vision_recognition_batch_requests(self, *, item: dict[str, Any], selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
        item_id = str(item["item_id"])
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        output_dir = visual_dir / "vision_outputs"
        output_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "stage": VISUAL_RECOGNIZE_STAGE,
            "item_id": item_id,
            "model": self.settings.visual_vision_model,
            "frame_count": len(selected),
            "updated_at": utc_now_iso(),
            "outputs": [],
        }
        requests: list[dict[str, Any]] = []
        selected = self._resolve_selected_frames(item_id=item_id, selected=selected)
        for ordinal, frame in enumerate(selected, start=1):
            output_path = output_dir / f"frame_{ordinal:04d}.json"
            manifest["outputs"].append({"ordinal": ordinal, "output_path": str(output_path), "frame": frame})
            if output_path.exists():
                continue
            image_path = self.root / str(frame["path"])
            prompt = _build_vision_prompt(frame)
            body = build_chat_completion_payload(
                model=self.settings.visual_vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": _image_to_data_url(image_path)}},
                        ],
                    }
                ],
                temperature=0,
            )
            requests.append(
                {
                    "custom_id": f"{item_id}::{VISUAL_RECOGNIZE_STAGE}::{ordinal:04d}",
                    "item_id": item_id,
                    "title": str(item.get("title") or ""),
                    "stage": VISUAL_RECOGNIZE_STAGE,
                    "model": self.settings.visual_vision_model,
                    "body": body,
                    "input_hash": _sha256_text(json.dumps(body, ensure_ascii=False)),
                    "output_path": output_path,
                    "prompt_meta": {
                        "stage": VISUAL_RECOGNIZE_STAGE,
                        "ordinal": ordinal,
                        "frame": {key: value for key, value in frame.items() if key != "path"},
                        "image_path": frame.get("path"),
                    },
                }
            )
        write_json(visual_dir / "vision_recognition_manifest.json", manifest)
        return requests

    def process_frame_selection_batch_output(self, *, request: dict[str, Any], response_body: dict[str, Any]) -> None:
        content = _message_content(response_body)
        parsed = _parse_json_response(content)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("selected"), list):
            raise ValueError("visual frame selection response must be JSON with selected array")
        output_path = Path(str(request["output_path"]))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(
            output_path,
            {
                "custom_id": request.get("custom_id"),
                "item_id": request.get("item_id"),
                "usage": _usage(response_body),
                "content": content,
                "parsed": parsed,
                "prompt_meta": request.get("prompt_meta") or {},
                "updated_at": utc_now_iso(),
            },
        )

    def process_vision_recognition_batch_output(self, *, request: dict[str, Any], response_body: dict[str, Any]) -> None:
        content = _message_content(response_body)
        output_path = Path(str(request["output_path"]))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_meta = request.get("prompt_meta") or {}
        write_json(
            output_path,
            {
                "ordinal": prompt_meta.get("ordinal"),
                "frame": (self._recognition_frame_for_request(str(request["item_id"]), int(prompt_meta.get("ordinal") or 0)) or {}),
                "usage": _usage(response_body),
                "content": content,
                "parsed": _parse_json_response(content),
                "updated_at": utc_now_iso(),
            },
        )

    def process_vision_recognition_batch_error(self, *, request: dict[str, Any], error: dict[str, Any]) -> None:
        output_path = Path(str(request["output_path"]))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_meta = request.get("prompt_meta") or {}
        ordinal = int(prompt_meta.get("ordinal") or 0)
        write_json(
            output_path,
            {
                "ordinal": ordinal,
                "frame": (self._recognition_frame_for_request(str(request["item_id"]), ordinal) or {}),
                "usage": {},
                "content": "",
                "parsed": {},
                "skipped": True,
                "error": error,
                "updated_at": utc_now_iso(),
            },
        )

    def finalize_frame_selection_if_ready(self, item_id: str) -> bool:
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        manifest_path = visual_dir / "frame_selection_shards_manifest.json"
        if not manifest_path.exists():
            return False
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        selected: list[dict[str, Any]] = []
        usages: list[dict[str, int]] = []
        for shard in manifest.get("shards") or []:
            output_path = Path(str(shard.get("output_path") or ""))
            if not output_path.exists():
                return False
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            selected.extend((payload.get("parsed") or {}).get("selected") or [])
            usages.append(payload.get("usage") or {})
        selection = {
            "selected": self._resolve_selected_frames(
                item_id=item_id,
                selected=_dedupe_selected(selected),
            )[: self.settings.visual_max_select_per_full_budget],
            "usage": _sum_usage(usages),
            "updated_at": utc_now_iso(),
        }
        write_json(visual_dir / "frame_selection.json", selection)
        return True

    def finalize_vision_notes_if_ready(self, item_id: str) -> bool:
        visual_dir = item_paths(self.paths, item_id).extracted_dir / "visual"
        manifest_path = visual_dir / "vision_recognition_manifest.json"
        if not manifest_path.exists():
            return False
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        outputs: list[dict[str, Any]] = []
        usages: list[dict[str, int]] = []
        for row in manifest.get("outputs") or []:
            output_path = Path(str(row.get("output_path") or ""))
            if not output_path.exists():
                return False
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            if not payload.get("frame"):
                payload["frame"] = row.get("frame") or {}
            outputs.append(payload)
            usages.append(payload.get("usage") or {})
        outputs = sorted(outputs, key=lambda row: int(row.get("ordinal") or 0))
        notes = self._render_vision_notes(outputs)
        write_json(visual_dir / "vision_notes.json", {"outputs": outputs})
        (visual_dir / "vision_notes.md").write_text(notes, encoding="utf-8")
        selection_usage = {}
        selection_path = visual_dir / "frame_selection.json"
        if selection_path.exists():
            selection_usage = json.loads(selection_path.read_text(encoding="utf-8")).get("usage") or {}
        vision_usage = _sum_usage(usages)
        write_json(
            visual_dir / "visual_cost.json",
            {
                "generated_at": utc_now_iso(),
                "frame_selection": {"model": self.settings.visual_frame_selection_model, "usage": selection_usage},
                "vision": {"model": self.settings.visual_vision_model, "usage": vision_usage},
                "total": _sum_usage([selection_usage, vision_usage]),
            },
        )
        return True

    def _ensure_ocr_artifacts(self, *, item: dict[str, Any], video_path: Path, visual_dir: Path) -> tuple[list[dict[str, Any]], bool]:
        source_hash = sha256_file(video_path)
        manifest_path = visual_dir / "scene_frames_manifest.json"
        ocr_path = visual_dir / "ocr.json"
        if manifest_path.exists() and ocr_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                ocr_payload = json.loads(ocr_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                manifest = {}
                ocr_payload = {}
            if manifest.get("source_sha256") == source_hash and isinstance(ocr_payload.get("rows"), list):
                rows = ocr_payload["rows"]
                if self._ocr_frames_exist(rows):
                    return rows, True

        for stale_name in [
            "frame_selection.json",
            "vision_notes.json",
            "vision_notes.md",
            "visual_cost.json",
            "frame_selection_shards_manifest.json",
            "vision_recognition_manifest.json",
        ]:
            (visual_dir / stale_name).unlink(missing_ok=True)
        for stale_dir in ["frame_selection_shards", "vision_outputs"]:
            target = visual_dir / stale_dir
            if target.exists():
                shutil.rmtree(target)
        rows, manifest = self._extract_and_ocr_frames(item=item, video_path=video_path, visual_dir=visual_dir, source_hash=source_hash)
        write_json(ocr_path, {"summary": self._ocr_summary(item, video_path, manifest, rows), "rows": rows})
        return rows, False

    def _load_current_ocr_rows(self, *, video_path: Path, visual_dir: Path) -> dict[str, Any]:
        manifest_path = visual_dir / "scene_frames_manifest.json"
        ocr_path = visual_dir / "ocr.json"
        if not manifest_path.exists() or not ocr_path.exists():
            return {
                "ready": False,
                "status": "needs_visual_extract",
                "error": "missing visual OCR artifact; run extract before normalize",
            }
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            ocr_payload = json.loads(ocr_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            return {
                "ready": False,
                "status": "invalid_visual_ocr",
                "error": f"invalid visual OCR artifact: {exc}",
            }
        if manifest.get("source_sha256") != sha256_file(video_path):
            return {
                "ready": False,
                "status": "stale_visual_extract",
                "error": "visual OCR artifact is stale; run extract before normalize",
            }
        rows = ocr_payload.get("rows")
        if not isinstance(rows, list):
            return {
                "ready": False,
                "status": "invalid_visual_ocr",
                "error": "visual OCR artifact must contain rows array",
            }
        return {"ready": True, "status": "ocr_ready", "rows": rows, "manifest": manifest}

    def _is_cache_current(self, *, video_path: Path, visual_dir: Path) -> bool:
        manifest_path = visual_dir / "scene_frames_manifest.json"
        if not manifest_path.exists():
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return False
        return manifest.get("source_sha256") == sha256_file(video_path)

    def _write_empty_visual_notes(self, visual_dir: Path, *, status: str) -> None:
        (visual_dir / "vision_notes.md").write_text("# Visual Evidence Notes\n\nNo useful visual evidence selected.\n", encoding="utf-8")
        write_json(visual_dir / "vision_notes.json", {"outputs": [], "status": status})
        write_json(
            visual_dir / "visual_cost.json",
            {
                "generated_at": utc_now_iso(),
                "frame_selection": {"model": self.settings.visual_frame_selection_model, "usage": {}},
                "vision": {"model": self.settings.visual_vision_model, "usage": {}},
                "total": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "status": status,
            },
        )

    def _recognition_frame_for_request(self, item_id: str, ordinal: int) -> dict[str, Any] | None:
        manifest_path = item_paths(self.paths, item_id).extracted_dir / "visual" / "vision_recognition_manifest.json"
        if not manifest_path.exists():
            return None
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for row in manifest.get("outputs") or []:
            if int(row.get("ordinal") or 0) == ordinal:
                return row.get("frame") or {}
        return None

    def _resolve_selected_frames(self, *, item_id: str, selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Resolve model-selected frames against local OCR rows.

        Frame selection is produced by an LLM and may rewrite paths or item ids.
        The selected frame index is the only field we trust for locating files.
        """
        rows_by_index = self._ocr_rows_by_index(item_id)
        result: list[dict[str, Any]] = []
        for frame in _dedupe_selected(selected):
            try:
                index = int(frame.get("index"))
            except Exception:
                continue
            row = rows_by_index.get(index)
            if not row:
                continue
            rel_path = row.get("path")
            if not rel_path:
                continue
            image_path = Path(str(rel_path))
            if not image_path.is_absolute():
                image_path = self.root / str(rel_path)
            if not image_path.exists():
                continue
            resolved = dict(frame)
            resolved["index"] = index
            resolved["path"] = row.get("path")
            resolved["timestamp"] = row.get("timestamp") or frame.get("timestamp")
            for key in ["timestamp_seconds", "cleaned_chars", "numeric_token_count", "table_like_line_count", "info_score", "table_like_lines"]:
                if key in row:
                    resolved[key] = row.get(key)
            result.append(resolved)
        return result

    def _ocr_rows_by_index(self, item_id: str) -> dict[int, dict[str, Any]]:
        ocr_path = item_paths(self.paths, item_id).extracted_dir / "visual" / "ocr.json"
        if not ocr_path.exists():
            return {}
        try:
            payload = json.loads(ocr_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
        rows = payload.get("rows") if isinstance(payload, dict) else []
        result: dict[int, dict[str, Any]] = {}
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            try:
                index = int(row.get("index"))
            except Exception:
                continue
            result[index] = row
        return result

    def _raw_video_path(self, item_id: str) -> Path | None:
        assets = self.db.get_assets(item_id, "raw_video")
        if not assets:
            return None
        path = self.root / str(assets[0]["rel_path"])
        return path if path.exists() else None

    def _extract_and_ocr_frames(
        self,
        *,
        item: dict[str, Any],
        video_path: Path,
        visual_dir: Path,
        source_hash: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        duration_seconds = self._video_duration_seconds(video_path)
        hourly_cap = max(1, math.ceil(duration_seconds / 3600 * int(self.settings.visual_max_frames_per_hour)))
        per_minute_cap = max(1, int(self.settings.visual_max_frames_per_minute))
        frames_dir = visual_dir / "scene_frames"
        if frames_dir.exists():
            shutil.rmtree(frames_dir)
        frames_dir.mkdir(parents=True, exist_ok=True)
        selected_threshold = None
        candidate_info: list[tuple[Path, float | None]] = []
        raw_candidate_count = 0
        per_minute_limited_count = 0
        with tempfile.TemporaryDirectory(prefix="pkb_visual_frames_") as tmp:
            for threshold in self.settings.visual_scene_thresholds:
                tmp_dir = Path(tmp) / f"threshold_{str(threshold).replace('.', '_')}"
                tmp_dir.mkdir()
                stderr = _run_ffmpeg_scene_extract(
                    ffmpeg_path=self.settings.ffmpeg_path,
                    video_path=video_path,
                    candidates_dir=tmp_dir,
                    threshold=float(threshold),
                    width=1280,
                )
                paths = sorted(tmp_dir.glob("frame_*.jpg"))
                pts_times = _parse_pts_times(stderr)
                candidate_info = [(path, pts_times[index] if index < len(pts_times) else None) for index, path in enumerate(paths)]
                raw_candidate_count = len(candidate_info)
                per_minute_limited = _limit_frames_per_minute(candidate_info, per_minute_cap)
                per_minute_limited_count = len(per_minute_limited)
                selected_threshold = threshold
                if len(per_minute_limited) <= hourly_cap:
                    candidate_info = per_minute_limited
                    break
            candidate_info = _limit_frames_per_minute(candidate_info, per_minute_cap)
            per_minute_limited_count = len(candidate_info)
            if len(candidate_info) > hourly_cap:
                candidate_info = _deterministic_downsample(candidate_info, hourly_cap)
            copied: list[dict[str, Any]] = []
            for index, (source_path, pts_time) in enumerate(candidate_info, start=1):
                time_label = format_hms(pts_time or 0)
                output_path = frames_dir / f"candidate_{index:04d}_{time_label.replace(':', '-')}.jpg"
                shutil.copy2(source_path, output_path)
                copied.append({"index": index, "timestamp_seconds": pts_time, "timestamp": time_label, "path": output_path})

        rows = self._ocr_frames(copied)
        manifest = {
            "item_id": item["item_id"],
            "source_sha256": source_hash,
            "video_path": _relative(self.root, video_path),
            "duration_seconds": duration_seconds,
            "frame_cap": hourly_cap,
            "max_frames_per_hour": int(self.settings.visual_max_frames_per_hour),
            "max_frames_per_minute": per_minute_cap,
            "threshold": selected_threshold,
            "raw_candidate_count": raw_candidate_count,
            "per_minute_limited_count": per_minute_limited_count,
            "frame_count": len(rows),
            "generated_at": utc_now_iso(),
        }
        write_json(visual_dir / "scene_frames_manifest.json", manifest)
        return rows, manifest

    def _ocr_frames(self, frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
        workers = max(1, int(self.settings.visual_ocr_workers))
        tesseract_path = _default_tesseract_path(self.root)
        tessdata_dir = _default_tessdata_dir(self.root)
        jobs = [
            {
                **frame,
                "root": str(self.root),
                "tesseract": tesseract_path,
                "tessdata_dir": tessdata_dir,
            }
            for frame in frames
        ]
        rows: list[dict[str, Any]] = []
        if workers == 1:
            rows = [_ocr_frame(job) for job in jobs]
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_ocr_frame, job) for job in jobs]
                for future in as_completed(futures):
                    rows.append(future.result())
        return sorted(rows, key=lambda row: int(row["index"]))

    def _select_frames(self, *, item: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, int]]:
        frames = [_compact_frame(row) for row in rows]
        summary = self._ocr_summary(item, Path(""), {"frame_count": len(rows)}, rows)
        shards = _build_shards(frames=frames, ocr_summary=summary, target_prompt_tokens=self.settings.visual_target_prompt_tokens)
        selected: list[dict[str, Any]] = []
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for shard in shards:
            budget = _compute_shard_select_budget(
                estimated_prompt_tokens=shard["estimated_prompt_tokens"],
                select_budget_tokens=self.settings.visual_target_prompt_tokens,
                max_select_per_full_budget=self.settings.visual_max_select_per_full_budget,
                min_select_per_shard=2,
            )
            prompt = _build_selection_prompt(summary=summary, frames=shard["frames"], max_select=budget, shard=shard, shard_count=len(shards))
            payload = self._chat_json(model=self.settings.visual_frame_selection_model, prompt=prompt)
            usage = _usage(payload)
            total_usage = _sum_usage([total_usage, usage])
            content = _message_content(payload)
            parsed = _parse_json_response(content) or {"selected": []}
            selected.extend(parsed.get("selected") or [])
        return {"selected": _dedupe_selected(selected)[: self.settings.visual_max_select_per_full_budget]}, total_usage

    def _recognize_selected_frames(self, selected: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
        outputs: list[dict[str, Any]] = []
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for ordinal, frame in enumerate(selected, start=1):
            image_path = self.root / str(frame["path"])
            prompt = _build_vision_prompt(frame)
            payload = self._chat_json(
                model=self.settings.visual_vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": _image_to_data_url(image_path)}},
                        ],
                    }
                ],
            )
            usage = _usage(payload)
            total_usage = _sum_usage([total_usage, usage])
            content = _message_content(payload)
            outputs.append(
                {
                    "ordinal": ordinal,
                    "frame": frame,
                    "usage": usage,
                    "content": content,
                    "parsed": _parse_json_response(content),
                }
            )
        return outputs, total_usage

    def _chat_json(
        self,
        *,
        model: str,
        prompt: str | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        response = httpx.post(
            f"{self._api_base_url()}/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.llm_api_key}", "Content-Type": "application/json"},
            json=build_chat_completion_payload(
                model=model,
                messages=messages or [{"role": "user", "content": prompt or ""}],
                temperature=0,
            ),
            timeout=self.settings.llm_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def _api_base_url(self) -> str:
        base_url = self.settings.llm_base_url.rstrip("/")
        if base_url.endswith("/chat/completions"):
            return base_url[: -len("/chat/completions")]
        if base_url.endswith("/v1"):
            return base_url
        return f"{base_url}/v1"

    def _video_duration_seconds(self, video_path: Path) -> float:
        completed = subprocess.run(
            [
                self.settings.ffprobe_path,
                "-hide_banner",
                "-loglevel",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(self.root),
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip())
        return max(1.0, float(completed.stdout.strip() or "1"))

    def _ocr_summary(self, item: dict[str, Any], video_path: Path, manifest: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        high_info_frames = sum(1 for row in rows if int(row.get("info_score") or 0) >= 500)
        return {
            "item": {
                "item_id": item.get("item_id"),
                "title": item.get("title"),
                "source_type": item.get("source_type"),
                "published_at": item.get("source_published_at"),
            },
            "video_path": _relative(self.root, video_path) if video_path and video_path != Path("") else "",
            "method": manifest,
            "frame_count": len(rows),
            "cleaned_chars": sum(int(row.get("cleaned_chars") or 0) for row in rows),
            "total_numeric_tokens": sum(int(row.get("numeric_token_count") or 0) for row in rows),
            "total_table_like_lines": sum(int(row.get("table_like_line_count") or 0) for row in rows),
            "high_info_frame_count": high_info_frames,
        }

    def _render_vision_notes(self, outputs: list[dict[str, Any]]) -> str:
        lines = ["# Visual Evidence Notes", ""]
        rendered = 0
        for output in outputs:
            if output.get("skipped"):
                continue
            frame = output["frame"]
            parsed = output.get("parsed")
            lines.extend([f"## Candidate {output['ordinal']}: {frame.get('timestamp')}", "", f"- Path: `{frame.get('path')}`", ""])
            rendered += 1
            if not parsed:
                lines.extend(["```text", output.get("content") or "", "```", ""])
                continue
            lines.extend(
                [
                    f"- Low value: {parsed.get('low_value')}",
                    f"- Visual type: {parsed.get('visual_type')}",
                    f"- Title: {parsed.get('title')}",
                    f"- Readability: {parsed.get('readability')}",
                    "",
                    "### Summary For Normalize",
                    "",
                    str(parsed.get("summary_for_normalize") or ""),
                    "",
                ]
            )
            for idx, table in enumerate(parsed.get("tables") or [], start=1):
                columns = [str(col) for col in table.get("columns") or []]
                rows = table.get("rows") or []
                if not columns or not rows:
                    continue
                lines.extend([f"#### {table.get('table_title') or f'Table {idx}'}", "", "| " + " | ".join(_safe(col) for col in columns) + " |"])
                lines.append("| " + " | ".join("---" for _ in columns) + " |")
                for row in rows[:30]:
                    cells = row.get("cells") if isinstance(row, dict) else row
                    cells = [str(cell) for cell in (cells or [])]
                    cells += [""] * max(0, len(columns) - len(cells))
                    lines.append("| " + " | ".join(_safe(cell) for cell in cells[: len(columns)]) + " |")
                lines.append("")
            if parsed.get("key_numbers"):
                lines.extend(["### Key Numbers", ""])
                for number in parsed.get("key_numbers") or []:
                    lines.append(f"- {number.get('label')}: {number.get('value')} {number.get('unit')} ({number.get('context')})")
                lines.append("")
            if parsed.get("uncertain_or_unreadable"):
                lines.extend(["### Uncertain", ""])
                for item in parsed.get("uncertain_or_unreadable") or []:
                    lines.append(f"- {item}")
                lines.append("")
        if rendered == 0:
            lines.append("No useful visual evidence selected.")
        return "\n".join(lines).strip() + "\n"


def _ocr_frame(job: dict[str, Any]) -> dict[str, Any]:
    image_path = Path(job["path"])
    raw_text = _normalize_text(_run_tesseract(
        image_path=image_path,
        tesseract=str(job["tesseract"]),
        tessdata_dir=str(job["tessdata_dir"]),
        lang="chi_sim+eng",
        psm="6",
    ))
    cleaned_text, removed_lines = _clean_ocr_text(raw_text)
    numeric_tokens = NUMBER_RE.findall(cleaned_text)
    table_like_lines = [line for line in cleaned_text.splitlines() if _is_table_like_line(line)]
    cleaned_chars = _count_chars(cleaned_text)
    info_score = cleaned_chars + len(numeric_tokens) * 25 + len(table_like_lines) * 80
    root = Path(job["root"])
    return {
        "index": job["index"],
        "timestamp_seconds": job.get("timestamp_seconds"),
        "timestamp": job.get("timestamp"),
        "path": _relative(root, image_path),
        "raw_chars": _count_chars(raw_text),
        "cleaned_chars": cleaned_chars,
        "removed_line_count": len(removed_lines),
        "numeric_token_count": len(numeric_tokens),
        "table_like_line_count": len(table_like_lines),
        "info_score": info_score,
        "raw_text": raw_text,
        "cleaned_text": cleaned_text,
        "removed_lines": removed_lines[:50],
        "table_like_lines": table_like_lines[:20],
    }


def _run_ffmpeg_scene_extract(*, ffmpeg_path: str, video_path: Path, candidates_dir: Path, threshold: float, width: int) -> str:
    completed = subprocess.run(
        [
            ffmpeg_path,
            "-hide_banner",
            "-i",
            str(video_path),
            "-vf",
            f"select='gt(scene,{threshold})',scale={width}:-2:force_original_aspect_ratio=decrease,showinfo",
            "-vsync",
            "vfr",
            "-q:v",
            "3",
            str(candidates_dir / "frame_%05d.jpg"),
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr)
    return completed.stderr


def _run_tesseract(*, image_path: Path, tesseract: str, tessdata_dir: str, lang: str, psm: str) -> str:
    env = os.environ.copy()
    tesseract_path = Path(tesseract)
    if "tesseract_local" in tesseract_path.as_posix():
        local_root = next((parent for parent in tesseract_path.parents if parent.name == "root"), None)
        if local_root is not None:
            lib_dirs = [local_root / "usr" / "lib", local_root / "usr" / "lib" / "x86_64-linux-gnu"]
            existing = [str(path) for path in lib_dirs if path.exists()]
            if existing:
                env["LD_LIBRARY_PATH"] = ":".join([*existing, env.get("LD_LIBRARY_PATH", "")]).rstrip(":")
    command = [tesseract, str(image_path), "stdout", "-l", lang, "--psm", psm]
    if Path(tessdata_dir).exists():
        command.extend(["--tessdata-dir", tessdata_dir])
    completed = subprocess.run(
        command,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip())
    return completed.stdout


def _default_tesseract_path(root: Path) -> str:
    candidate = root / "data" / "tool_cache" / "tesseract_local" / "root" / "usr" / "bin" / "tesseract"
    return str(candidate) if candidate.exists() else "tesseract"


def _default_tessdata_dir(root: Path) -> str:
    return str(root / "data" / "tool_cache" / "tesseract_local" / "root" / "usr" / "share" / "tesseract-ocr" / "4.00" / "tessdata")


def _parse_pts_times(stderr: str) -> list[float]:
    return [float(match.group("time")) for line in stderr.splitlines() if (match := SHOWINFO_TIME_RE.search(line))]


def _deterministic_downsample(frames: list[tuple[Path, float | None]], cap: int) -> list[tuple[Path, float | None]]:
    if len(frames) <= cap:
        return frames
    result: list[tuple[Path, float | None]] = []
    for slot in range(cap):
        index = min(len(frames) - 1, int(round(slot * (len(frames) - 1) / max(1, cap - 1))))
        result.append(frames[index])
    return result


def _limit_frames_per_minute(frames: list[tuple[Path, float | None]], per_minute_cap: int) -> list[tuple[Path, float | None]]:
    if per_minute_cap <= 0:
        return frames
    buckets: dict[int, list[tuple[Path, float | None]]] = {}
    unknown_time_frames: list[tuple[Path, float | None]] = []
    for frame in frames:
        timestamp = frame[1]
        if timestamp is None:
            unknown_time_frames.append(frame)
            continue
        minute = int(max(0.0, timestamp) // 60)
        buckets.setdefault(minute, []).append(frame)

    limited: list[tuple[Path, float | None]] = []
    for minute in sorted(buckets):
        limited.extend(_deterministic_downsample(buckets[minute], per_minute_cap))
    if unknown_time_frames:
        limited.extend(_deterministic_downsample(unknown_time_frames, per_minute_cap))
    order = {id(frame): index for index, frame in enumerate(frames)}
    return sorted(limited, key=lambda frame: order.get(id(frame), 0))


def _normalize_text(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _clean_ocr_text(text: str) -> tuple[str, list[str]]:
    kept: list[str] = []
    removed: list[str] = []
    for line in text.splitlines():
        compact = line.strip()
        if not compact:
            continue
        if len(COUNTABLE_RE.findall(compact)) <= 1:
            removed.append(compact)
            continue
        kept.append(compact)
    return "\n".join(kept).strip(), removed


def _count_chars(text: str) -> int:
    return len(COUNTABLE_RE.findall(text))


def _is_table_like_line(line: str) -> bool:
    numbers = NUMBER_RE.findall(line)
    if len(numbers) >= 2:
        return True
    if not numbers:
        return False
    separators = line.count("|") + line.count("\t") + line.count(",") + line.count("，")
    countable_chars = len(COUNTABLE_RE.findall(line))
    return separators >= 2 or countable_chars >= 18


def _compact_frame(row: dict[str, Any]) -> dict[str, Any]:
    signal_lines = _select_signal_lines(row, max_lines=3, max_chars=260)
    return {
        "index": row.get("index"),
        "timestamp": row.get("timestamp"),
        "cleaned_chars": row.get("cleaned_chars"),
        "numeric_token_count": row.get("numeric_token_count"),
        "table_like_line_count": row.get("table_like_line_count"),
        "info_score": row.get("info_score"),
        "table_like_lines": signal_lines,
        "preview": _build_compact_preview(row, signal_lines=signal_lines, max_chars=360),
    }


def _build_compact_preview(row: dict[str, Any], *, signal_lines: list[str], max_chars: int) -> str:
    selected: list[str] = []
    seen: set[str] = set()
    for line in [*signal_lines, *_select_signal_lines(row, max_lines=6, max_chars=max_chars)]:
        compact = " ".join(str(line).split())
        if not compact or compact in seen:
            continue
        seen.add(compact)
        selected.append(compact)
        preview = " | ".join(selected)
        if len(preview) >= max_chars:
            return preview[:max_chars].rstrip()
    if selected:
        return " | ".join(selected)[:max_chars].rstrip()
    return str(row.get("cleaned_text") or "")[:max_chars].rstrip()


def _select_signal_lines(row: dict[str, Any], *, max_lines: int, max_chars: int) -> list[str]:
    candidates: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    raw_lines = [*(row.get("table_like_lines") or []), *str(row.get("cleaned_text") or "").splitlines()]
    for order, line in enumerate(raw_lines):
        compact = " ".join(str(line).split())
        if not compact or compact in seen:
            continue
        seen.add(compact)
        score = _line_info_score(compact)
        if score <= 0:
            continue
        candidates.append((score, order, compact))

    selected = sorted(candidates, key=lambda item: (-item[0], item[1]))[: max_lines * 3]
    selected = sorted(selected, key=lambda item: item[1])
    result: list[str] = []
    total_chars = 0
    for _, _, line in selected:
        if len(result) >= max_lines:
            break
        if result and total_chars + len(line) > max_chars:
            continue
        result.append(line)
        total_chars += len(line)
    return result


def _line_info_score(line: str) -> int:
    numbers = NUMBER_RE.findall(line)
    countable_chars = len(COUNTABLE_RE.findall(line))
    cjk_chars = sum(1 for char in line if "\u4e00" <= char <= "\u9fff")
    separators = line.count("|") + line.count("\t") + line.count(",") + line.count("，")
    if cjk_chars < 6 and len(numbers) < 3 and separators < 2:
        return 0
    score = countable_chars + len(numbers) * 25 + separators * 15
    if len(numbers) >= 2:
        score += 50
    return max(0, score)


def _build_shards(*, frames: list[dict[str, Any]], ocr_summary: dict[str, Any], target_prompt_tokens: int) -> list[dict[str, Any]]:
    shards: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    current_chars = 0
    base_chars = len(json.dumps(ocr_summary, ensure_ascii=False)) + 4500
    target_chars = max(8000, int(target_prompt_tokens * PROMPT_TOKEN_CHAR_RATIO))
    for frame in frames:
        frame_chars = len(json.dumps(frame, ensure_ascii=False, indent=2))
        if current and base_chars + current_chars + frame_chars > target_chars:
            shards.append(_make_shard(len(shards) + 1, current, base_chars + current_chars))
            current = []
            current_chars = 0
        current.append(frame)
        current_chars += frame_chars
    if current:
        shards.append(_make_shard(len(shards) + 1, current, base_chars + current_chars))
    return shards


def _make_shard(index: int, frames: list[dict[str, Any]], estimated_prompt_chars: int) -> dict[str, Any]:
    return {
        "index": index,
        "frames": frames,
        "frame_count": len(frames),
        "estimated_prompt_tokens": int(estimated_prompt_chars / PROMPT_TOKEN_CHAR_RATIO),
    }


def _compute_shard_select_budget(*, estimated_prompt_tokens: int, select_budget_tokens: int, max_select_per_full_budget: int, min_select_per_shard: int) -> int:
    proportional = int((estimated_prompt_tokens / max(1, select_budget_tokens)) * max_select_per_full_budget + 0.999)
    return max(min_select_per_shard, min(max_select_per_full_budget, proportional))


def _build_selection_prompt(*, summary: dict[str, Any], frames: list[dict[str, Any]], max_select: int, shard: dict[str, Any], shard_count: int) -> str:
    return f"""你是视频会议知识库的低成本视觉帧预筛选器。你只能看到 OCR 文本摘要，看不到图片。

任务：从当前第 {shard['index']}/{shard_count} 个分片中最多选择 {max_select} 张值得发送给视觉模型的图片。

选择标准：
- 结构化信息密度高的页面优先：多行多列数据表、图表、看板、报表、包含多个可比较指标或时间序列的页面。
- 普通文字页、桌面、软件菜单、重复帧、只有孤立数字且不能形成结构的信息不要选。
- 同一张幻灯片或表格重复出现时只选最清晰、信息最完整的一张。

输出严格 JSON：
{{"selected":[{{"index":1,"timestamp":"00:00:00","reason":"...","expected_visual_task":"table_structure","duplicate_group":"...","confidence":"high"}}],"rejected_patterns":[],"notes":""}}

OCR 全局统计：
```json
{json.dumps(summary, ensure_ascii=False, indent=2)}
```

候选帧：
```json
{json.dumps(frames, ensure_ascii=False, indent=2)}
```
"""


def _build_vision_prompt(frame: dict[str, Any]) -> str:
    return f"""你在为个人投研知识库做会议截图识别。只根据当前图片输出，不要使用外部知识，不要补写。

目标：
- 读出图片中真实存在的表格、数字、标题、行列结构和结论文字。
- 看不清就写 unclear，不要猜。
- 保留单位、年份、币种、百分比、公司名、分部名。
- 术语按图片原文输出，不要主动翻译或补充括号译名；不要写“中文（English）”或“English（中文）”这类合并表达。

输出严格 JSON，不要 Markdown：
{{"low_value":false,"visual_type":"table | chart | slide_text | spreadsheet | mixed | unclear","title":"","readability":"high | medium | low","what_is_visible":"","tables":[{{"table_title":"","columns":[],"rows":[{{"cells":[]}}],"unit":"","notes":""}}],"charts":[],"key_numbers":[{{"label":"","value":"","unit":"","context":""}}],"summary_for_normalize":"","uncertain_or_unreadable":[],"search_terms":[]}}

候选帧元信息：
```json
{json.dumps(frame, ensure_ascii=False, indent=2)}
```
"""


def _message_content(response_payload: dict[str, Any]) -> str:
    return str(response_payload["choices"][0]["message"]["content"] or "")


def _parse_json_response(content: str) -> dict[str, Any] | None:
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _dedupe_selected(selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen_groups: set[str] = set()
    seen_indices: set[int] = set()
    for item in selected:
        try:
            index = int(item.get("index"))
        except Exception:
            continue
        group = str(item.get("duplicate_group") or f"frame-{index}")
        if index in seen_indices or group in seen_groups:
            continue
        seen_indices.add(index)
        seen_groups.add(group)
        result.append(item)
    return result


def _image_to_data_url(path: Path) -> str:
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/jpeg;base64,{data}"


def _usage(payload: dict[str, Any]) -> dict[str, int]:
    usage = payload.get("usage") or {}
    return {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }


def _sum_usage(rows: list[dict[str, int]]) -> dict[str, int]:
    return {
        "prompt_tokens": sum(int(row.get("prompt_tokens") or 0) for row in rows),
        "completion_tokens": sum(int(row.get("completion_tokens") or 0) for row in rows),
        "total_tokens": sum(int(row.get("total_tokens") or 0) for row in rows),
    }


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _safe(value: Any) -> str:
    return str(value if value is not None else "").replace("|", r"\|").replace("\n", " ")
