from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from filelock import FileLock

from ..config import AppPaths, Settings
from ..db import Database
from ..storage import stable_id, write_json
from ..utils import utc_now_iso
from .clients import DashScopeEmbeddingClient, _normalize_embedding_usage, _sum_usages
from .documents import DocumentBuilder, TopicCardDocument
from .embedding_identity import EMBEDDING_SPACE_FIELD, EmbeddingSpace
from .local_index import LocalIndex
from .utils import index_cleanup_target

logger = logging.getLogger(__name__)

INDEX_BATCH_TOOL_DIR = "index_batches"
INDEX_BATCH_STAGE = "embedding_index"
INDEX_BATCH_SCHEMA_VERSION = 3
INDEX_BACKEND = "sqlite"
TERMINAL_FAILED_BATCH_STATUSES = {"failed", "cancelled", "expired"}


def _pending_items(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in manifest.get("items") or [] if not item.get("applied")]


class IndexService:
    def __init__(self, *, paths: AppPaths, settings: Settings, db: Database) -> None:
        self.paths = paths
        self.settings = settings
        self.db = db
        self.cleanup_target = index_cleanup_target()
        self.builder = DocumentBuilder(db=db)
        self.embedding_space = EmbeddingSpace.from_settings(settings)
        self.embedding_space_id = self.embedding_space.id
        self.embedding_client = DashScopeEmbeddingClient(settings=settings)

    def index_lock(self) -> FileLock:
        """Serialize index writes and local invalidation across web and CLI processes."""
        return FileLock(self.paths.tool_cache_dir / ".index.lock")

    def queue_local_index_cleanup(self, item_ids: Iterable[str]) -> None:
        self.db.queue_index_cleanup(self.cleanup_target, item_ids)

    def pending_index_cleanup(self) -> list[str]:
        return self.db.pending_index_cleanup(self.cleanup_target)

    def check_connection(self) -> dict[str, Any]:
        return LocalIndex(paths=self.paths, settings=self.settings).check_connection()

    def index_items(
        self,
        items: list[dict[str, Any]],
        *,
        recreate: bool = False,
    ) -> list[dict[str, Any]]:
        with self.index_lock():
            return self._index_items(items, recreate=recreate)

    def _index_items(self, items: list[dict[str, Any]], *, recreate: bool) -> list[dict[str, Any]]:
        client = LocalIndex(paths=self.paths, settings=self.settings)
        cleaned_item_ids = self._prepare_index(client, recreate=recreate)
        results: list[dict[str, Any]] = []
        for position, item in enumerate(items, start=1):
            item_id = str(item["item_id"])
            note = self.db.get_normalized_note(item_id)
            try:
                documents = self.builder.build(item)
                skipped = self._skip_item(
                    client,
                    item_id,
                    documents,
                    note,
                    already_cleaned=item_id in cleaned_item_ids,
                    recreate=recreate,
                )
                if skipped:
                    results.append(skipped)
                    continue
                vectors = self.embedding_client.embed_texts([document.embedding_text for document in documents])
                embedding_usage = getattr(self.embedding_client, "last_usage", {}) or {}
                if not isinstance(embedding_usage, dict):
                    embedding_usage = {}
                embedding_usage_events = getattr(self.embedding_client, "last_usage_events", []) or []
                if not isinstance(embedding_usage_events, list):
                    embedding_usage_events = []
                if len(vectors) != len(documents) or any(not self.embedding_space.matches_vector(v) for v in vectors):
                    raise RuntimeError("Expected one embedding of the configured dimension per topic card")
                embedded_documents = [
                    self._with_embedding(document, vector) for document, vector in zip(documents, vectors, strict=True)
                ]
                deleted = client.replace_item(embedded_documents)
                results.append(
                    self._indexed_result(
                        item_id=item_id,
                        note=note,
                        document_count=len(embedded_documents),
                        deleted=deleted,
                        usage=embedding_usage,
                        usage_metadata={"batches": embedding_usage_events},
                    )
                )
            except Exception as exc:
                logger.error(
                    "Indexing stopped at item_id=%s position=%d/%d recreate=%s", item_id, position, len(items), recreate
                )
                self._record_index_status(item_id=item_id, status="failed", note=note, error_text=str(exc))
                raise
        return results

    def record_missing_index_failure(self, item_id: str, *, error_text: str) -> None:
        """Keep a single-item setup error visible without overwriting an existing result."""
        with self.index_lock():
            if self.db.get_item_index_status(item_id) is not None:
                return
            note = self.db.get_normalized_note(item_id)
            if note and note.get("status") == "succeeded":
                self._record_index_status(item_id=item_id, status="failed", note=note, error_text=error_text)

    def index_items_batch(
        self,
        items: list[dict[str, Any]],
        *,
        recreate: bool = False,
        collect_only: bool = False,
    ) -> list[dict[str, Any]]:
        if collect_only:
            return self.collect_batch_updates()
        results = [] if recreate else self.collect_batch_updates()
        with self.index_lock():
            results.extend(self._index_items_batch(items, recreate=recreate))
        return results

    def _index_items_batch(self, items: list[dict[str, Any]], *, recreate: bool) -> list[dict[str, Any]]:
        client = LocalIndex(paths=self.paths, settings=self.settings)
        cleaned_item_ids = self._prepare_index(client, recreate=recreate)
        if not items:
            return []
        index_uuid = client.get_current_index_uuid()
        if not index_uuid:
            raise RuntimeError("SQLite index UUID could not be verified for embedding batch submission")
        index_target = {"backend": INDEX_BACKEND, "index_uuid": index_uuid}
        pending_item_ids = self._pending_batch_item_ids(index_target)
        results: list[dict[str, Any]] = []
        request_rows: list[dict[str, Any]] = []
        manifest_documents: list[dict[str, Any]] = []
        manifest_items: dict[str, dict[str, Any]] = {}
        for item in items:
            item_id = str(item["item_id"])
            note = self.db.get_normalized_note(item_id)
            if item_id in pending_item_ids:
                results.append(
                    {
                        "item_id": item_id,
                        "status": "blocked",
                        "stage": INDEX_BATCH_STAGE,
                        "reason": "pending_batch",
                    }
                )
                continue
            try:
                documents = self.builder.build(item)
                skipped = self._skip_item(
                    client,
                    item_id,
                    documents,
                    note,
                    already_cleaned=item_id in cleaned_item_ids,
                    recreate=recreate,
                )
                if skipped:
                    results.append(skipped)
                    continue
                manifest_items[item_id] = {
                    "item_id": item_id,
                    "note_updated_at": (note or {}).get("updated_at"),
                    "index_generation": self.db.get_index_generation(self.cleanup_target, item_id),
                    "document_count": len(documents),
                }
                for document in documents:
                    custom_id = f"{document.id}::embedding"
                    request_rows.append(
                        {
                            "custom_id": custom_id,
                            "method": "POST",
                            "url": "/v1/embeddings",
                            "body": {
                                "model": self.embedding_space.model,
                                "input": document.embedding_text,
                                "dimensions": self.embedding_space.dimension,
                                "encoding_format": "float",
                            },
                        }
                    )
                    manifest_documents.append(
                        {
                            "custom_id": custom_id,
                            "item_id": item_id,
                            "document_id": document.id,
                            "payload": document.payload,
                            "embedding_text": document.embedding_text,
                        }
                    )
            except Exception as exc:
                self._record_index_status(item_id=item_id, status="failed", note=note, error_text=str(exc))
                results.append(
                    {"item_id": item_id, "status": "failed", "stage": INDEX_BATCH_STAGE, "error_text": str(exc)}
                )
        if not request_rows:
            return results
        submitted = self._submit_embedding_batch(
            request_rows=request_rows,
            manifest_items=list(manifest_items.values()),
            manifest_documents=manifest_documents,
            index_target=index_target,
        )
        for item in manifest_items.values():
            item_id = str(item["item_id"])
            note = self.db.get_normalized_note(item_id)
            self._record_index_status(
                item_id=item_id,
                status="submitted",
                note=note,
                document_count=int(item.get("document_count") or 0),
            )
            results.append(
                {
                    "item_id": item_id,
                    "status": "submitted",
                    "stage": INDEX_BATCH_STAGE,
                    "batch_id": submitted["batch_id"],
                    "documents": item.get("document_count"),
                }
            )
        return results

    def collect_batch_updates(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        client = LocalIndex(paths=self.paths, settings=self.settings)
        for manifest_path in self._pending_manifest_paths():
            batch_id = ""
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                batch_id = str(manifest.get("batch_id") or "")
                blocked = {"status": "blocked", "stage": INDEX_BATCH_STAGE, "batch_id": batch_id}
                version = manifest.get("schema_version")
                if version in (1, 2):
                    # Neither schema binds the batch to a local index generation.
                    with self.index_lock():
                        if manifest_path.exists():
                            self._move_manifest_completed(manifest_path)
                            reason = "legacy_batch_target_unknown" if version == 1 else "legacy_batch_backend"
                            results.append({**blocked, "reason": reason})
                    continue
                if version != INDEX_BATCH_SCHEMA_VERSION:
                    results.append({**blocked, "reason": "unsupported_batch_manifest"})
                    continue
                saved_target = manifest.get("index_target")
                if (
                    manifest.get("embedding_space") != self.embedding_space.metadata()
                    or not isinstance(saved_target, dict)
                    or saved_target.get("backend") != INDEX_BACKEND
                ):
                    results.append({**blocked, "reason": "batch_config_mismatch"})
                    continue
                pending_items = _pending_items(manifest)
                if not any(self._is_current_batch_generation(item) for item in pending_items):
                    results.extend(self._skipped_batch_item(str(item["item_id"])) for item in pending_items)
                    with self.index_lock():
                        if manifest_path.exists():
                            self._move_manifest_completed(manifest_path)
                    continue
                index_uuid = client.get_current_index_uuid()
                if not index_uuid or saved_target.get("index_uuid") != index_uuid:
                    results.append({**blocked, "reason": "batch_index_mismatch"})
                    continue
                batch = self.embedding_client.get_batch(batch_id)
                with self.index_lock():
                    # Another collector can commit part of this batch while we poll the provider.
                    current = json.loads(manifest_path.read_text(encoding="utf-8"))
                    identity_fields = ("schema_version", "batch_id", "embedding_space", "index_target")
                    if any(current.get(key) != manifest.get(key) for key in identity_fields):
                        results.append({**blocked, "reason": "batch_manifest_changed"})
                        continue
                    manifest = current
                    status = str(batch.get("status") or "").lower()
                    manifest["remote_status"] = status
                    manifest["last_checked_at"] = utc_now_iso()
                    manifest["batch"] = batch
                    if status != "completed":
                        self._write_manifest(manifest_path, manifest)
                    if status in TERMINAL_FAILED_BATCH_STATUSES:
                        self._verify_batch_index(client, index_uuid)
                        results.extend(
                            self._fail_embedding_batch(manifest=manifest, error_text=f"embedding batch {status}")
                        )
                        self._move_manifest_completed(manifest_path)
                        continue
                    if status != "completed":
                        results.append(
                            {
                                "status": "pending_batch",
                                "stage": INDEX_BATCH_STAGE,
                                "batch_id": batch_id,
                                "remote_status": status or "unknown",
                                "items": len(manifest.get("items") or []),
                                "documents": len(manifest.get("documents") or []),
                            }
                        )
                        continue
                    try:
                        results.extend(
                            self._process_completed_embedding_batch(
                                manifest=manifest,
                                batch=batch,
                                client=client,
                                index_uuid=index_uuid,
                            )
                        )
                    finally:
                        # Preserve per-item progress without rewriting a large batch after every item.
                        self._write_manifest(manifest_path, manifest)
                    self._move_manifest_completed(manifest_path)
            except FileNotFoundError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.exception("index embedding batch collect failed batch_id=%s", batch_id)
                results.append(
                    {
                        "status": "failed",
                        "stage": INDEX_BATCH_STAGE,
                        "batch_id": batch_id,
                        "reason": "collect_failed",
                        "error_text": str(exc),
                    }
                )
        return results

    def _submit_embedding_batch(
        self,
        *,
        request_rows: list[dict[str, Any]],
        manifest_items: list[dict[str, Any]],
        manifest_documents: list[dict[str, Any]],
        index_target: dict[str, str],
    ) -> dict[str, str]:
        submitted_at = utc_now_iso()
        batch_key = f"index_batch_{uuid4().hex}"
        request_file = self._pending_dir() / f"{batch_key}.jsonl"
        request_file.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in request_rows) + "\n", encoding="utf-8"
        )
        input_file_id = self.embedding_client.upload_batch_file(request_file)
        batch = self.embedding_client.create_embedding_batch(input_file_id)
        batch_id = str(batch["id"])
        manifest = {
            "schema_version": INDEX_BATCH_SCHEMA_VERSION,
            "stage": INDEX_BATCH_STAGE,
            "batch_id": batch_id,
            "input_file_id": input_file_id,
            "request_file": str(request_file),
            "embedding_space": self.embedding_space.metadata(),
            "index_target": index_target,
            "submitted_at": submitted_at,
            "remote_status": str(batch.get("status") or ""),
            "items": manifest_items,
            "documents": manifest_documents,
            "batch": batch,
        }
        manifest_path = self._pending_dir() / f"{batch_key}.json"
        self._write_manifest(manifest_path, manifest)
        return {"batch_id": batch_id, "input_file_id": input_file_id, "manifest_path": str(manifest_path)}

    def _verify_batch_index(self, client: LocalIndex, index_uuid: str) -> None:
        if client.get_current_index_uuid() != index_uuid:
            raise RuntimeError("SQLite index changed during embedding batch collection")

    def _process_completed_embedding_batch(
        self,
        *,
        manifest: dict[str, Any],
        batch: dict[str, Any],
        client: LocalIndex,
        index_uuid: str,
    ) -> list[dict[str, Any]]:
        items_by_id = {str(item["item_id"]): item for item in _pending_items(manifest)}
        active_ids = {item_id for item_id, item in items_by_id.items() if self._is_current_batch_generation(item)}
        results = [self._skipped_batch_item(item_id) for item_id in items_by_id if item_id not in active_ids]
        if not active_ids:
            return results
        output_by_custom_id: dict[str, dict[str, Any]] = {}
        failed_by_custom_id: dict[str, str] = {}
        output_file_id = str(batch.get("output_file_id") or "")
        if output_file_id:
            for row in self._read_batch_jsonl_file(output_file_id):
                custom_id = str(row.get("custom_id") or "")
                response = row.get("response") or {}
                status_code = int(response.get("status_code") or 0)
                if status_code and status_code != 200:
                    failed_by_custom_id[custom_id] = json.dumps(response.get("body") or response, ensure_ascii=False)
                    continue
                body = response.get("body") or {}
                if not body and isinstance(row.get("body"), dict):
                    body = row["body"]
                output_by_custom_id[custom_id] = body
        error_file_id = str(batch.get("error_file_id") or "")
        if error_file_id:
            for row in self._read_batch_jsonl_file(error_file_id):
                custom_id = str(row.get("custom_id") or "")
                failed_by_custom_id[custom_id] = json.dumps(row.get("error") or row, ensure_ascii=False)

        self._verify_batch_index(client, index_uuid)
        documents_by_item: dict[str, list[dict[str, Any]]] = {key: [] for key in items_by_id if key in active_ids}
        for document in manifest.get("documents") or []:
            item_id = str(document["item_id"])
            if item_id in documents_by_item:
                documents_by_item[item_id].append(document)
        for item_id, documents in documents_by_item.items():
            note = self.db.get_normalized_note(item_id)
            manifest_item = items_by_id[item_id]
            if not note or note.get("status") != "succeeded":
                self._record_index_status(
                    item_id=item_id,
                    status="failed",
                    note=note,
                    error_text="normalized note missing during batch collect",
                )
                results.append(
                    {
                        "item_id": item_id,
                        "status": "failed",
                        "stage": INDEX_BATCH_STAGE,
                        "error_text": "normalized note missing",
                    }
                )
                continue
            if str((note or {}).get("updated_at") or "") != str(manifest_item.get("note_updated_at") or ""):
                error_text = "normalized note changed after embedding batch submission"
                self._record_index_status(item_id=item_id, status="failed", note=note, error_text=error_text)
                results.append(
                    {"item_id": item_id, "status": "failed", "stage": INDEX_BATCH_STAGE, "error_text": error_text}
                )
                continue
            embedded_documents: list[TopicCardDocument] = []
            usages: list[dict[str, Any]] = []
            item_failed: list[str] = []
            if not documents or len(documents) != manifest_item.get("document_count"):
                item_failed.append("embedding batch document count mismatch")
            for document in documents:
                custom_id = str(document["custom_id"])
                if custom_id in failed_by_custom_id:
                    item_failed.append(f"{custom_id}: {failed_by_custom_id[custom_id]}")
                    continue
                body = output_by_custom_id.get(custom_id)
                if not isinstance(body, dict):
                    item_failed.append(f"{custom_id}: missing output")
                    continue
                data_rows = body.get("data") or []
                if not isinstance(data_rows, list) or len(data_rows) != 1 or not isinstance(data_rows[0], dict):
                    item_failed.append(f"{custom_id}: expected a single embedding")
                    continue
                vector = data_rows[0].get("embedding")
                if not self.embedding_space.matches_vector(vector):
                    item_failed.append(f"{custom_id}: missing or invalid embedding dimension")
                    continue
                usage = _normalize_embedding_usage(body.get("usage") or {})
                if usage:
                    usages.append(usage)
                card = TopicCardDocument(
                    id=str(document["document_id"]),
                    item_id=item_id,
                    payload=document["payload"],
                    embedding_text=str(document.get("embedding_text") or ""),
                )
                embedded_documents.append(self._with_embedding(card, vector))
            try:
                if item_failed:
                    raise ValueError("; ".join(item_failed[:5]))
                deleted = client.replace_item(embedded_documents)
            except ValueError as exc:
                # Invalid card data is terminal for this item. Storage errors keep the batch retryable.
                self._record_index_status(item_id=item_id, status="failed", note=note, error_text=str(exc))
                results.append(
                    {"item_id": item_id, "status": "failed", "stage": INDEX_BATCH_STAGE, "error_text": str(exc)}
                )
                continue
            result = self._indexed_result(
                item_id=item_id,
                note=note,
                document_count=len(embedded_documents),
                deleted=deleted,
                usage=_sum_usages(usages) if usages else {},
                usage_metadata={"batch_id": manifest["batch_id"], "batch_file": True},
            )
            manifest_item["applied"] = True
            results.append({**result, "stage": INDEX_BATCH_STAGE, "batch_id": manifest["batch_id"]})
        return results

    def _fail_embedding_batch(self, *, manifest: dict[str, Any], error_text: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for item in _pending_items(manifest):
            item_id = str(item["item_id"])
            if not self._is_current_batch_generation(item):
                results.append(self._skipped_batch_item(item_id))
                continue
            note = self.db.get_normalized_note(item_id)
            self._record_index_status(item_id=item_id, status="failed", note=note, error_text=error_text)
            results.append(
                {"item_id": item_id, "status": "failed", "stage": INDEX_BATCH_STAGE, "error_text": error_text}
            )
        return results

    def _read_batch_jsonl_file(self, file_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        text = self.embedding_client.download_file_text(file_id)
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
        return rows

    def _pending_batch_item_ids(self, index_target: dict[str, str]) -> set[str]:
        embedding_space = self.embedding_space.metadata()
        item_ids: set[str] = set()
        for manifest_path in self._pending_manifest_paths():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                continue
            if (
                manifest.get("schema_version") != INDEX_BATCH_SCHEMA_VERSION
                or manifest.get("embedding_space") != embedding_space
                or manifest.get("index_target") != index_target
            ):
                continue
            for item in _pending_items(manifest):
                if self._is_current_batch_generation(item):
                    item_ids.add(str(item["item_id"]))
        return item_ids

    def _is_current_batch_generation(self, manifest_item: dict[str, Any]) -> bool:
        item_id = str(manifest_item["item_id"])
        return (
            self.db.get_index_generation(self.cleanup_target, item_id) == manifest_item.get("index_generation")
            and self.db.get_item(item_id) is not None
        )

    def _skipped_batch_item(self, item_id: str) -> dict[str, Any]:
        return {"item_id": item_id, "status": "skipped", "stage": INDEX_BATCH_STAGE, "reason": "index_invalidated"}

    def _pending_dir(self) -> Path:
        root = self.paths.tool_cache_dir / INDEX_BATCH_TOOL_DIR / "pending"
        root.mkdir(parents=True, exist_ok=True)
        self._completed_dir().mkdir(parents=True, exist_ok=True)
        return root

    def _completed_dir(self) -> Path:
        return self.paths.tool_cache_dir / INDEX_BATCH_TOOL_DIR / "completed"

    def _pending_manifest_paths(self) -> list[Path]:
        return sorted(self._pending_dir().glob("*.json"))

    def _write_manifest(self, manifest_path: Path, manifest: dict[str, Any]) -> None:
        write_json(manifest_path, manifest)

    def _move_manifest_completed(self, manifest_path: Path) -> Path:
        completed_path = self._completed_dir() / manifest_path.name
        manifest_path.rename(completed_path)
        return completed_path

    def _record_index_status(
        self,
        *,
        item_id: str,
        status: str,
        note: dict[str, Any] | None,
        document_count: int = 0,
        error_text: str | None = None,
    ) -> None:
        now = utc_now_iso()
        if status in {"submitted", "succeeded"}:
            self.db.remember_index_target(self.cleanup_target, item_id)
        self.db.upsert_item_index_status(
            {
                "item_id": item_id,
                "backend": INDEX_BACKEND,
                "status": status,
                "indexed_at": now if status == "succeeded" else None,
                "note_updated_at": (note or {}).get("updated_at"),
                "document_count": int(document_count),
                "error_text": error_text,
                "updated_at": now,
            }
        )

    def _record_embedding_usage(
        self, *, item_id: str, operation: str, usage: dict[str, Any], metadata: dict[str, Any]
    ) -> None:
        created_at = utc_now_iso()
        self.db.insert_llm_usage_event(
            {
                "event_id": stable_id("usage", f"{operation}:{item_id}:{created_at}", length=32),
                "scope_type": "item",
                "scope_id": item_id,
                "operation": operation,
                "provider": self.embedding_space.provider,
                "model": self.embedding_space.model,
                "usage_json": usage,
                "metadata_json": metadata,
                "created_at": created_at,
            }
        )

    def _skip_item(
        self,
        client: LocalIndex,
        item_id: str,
        documents: list[TopicCardDocument],
        note: dict[str, Any] | None,
        *,
        already_cleaned: bool,
        recreate: bool,
    ) -> dict[str, Any] | None:
        if not documents:
            deleted = 0 if already_cleaned else client.delete_items([item_id]).get("deleted", 0)
            self.db.delete_item_index_status(item_id)
            return {
                "item_id": item_id,
                "status": "skipped",
                "reason": "missing_supported_normalized_note",
                "deleted_stale_documents": deleted,
            }
        if recreate or not client.item_is_current(documents):
            return None
        self._record_index_status(item_id=item_id, status="succeeded", note=note, document_count=len(documents))
        return {"item_id": item_id, "status": "skipped", "reason": "already_indexed", "documents": len(documents)}

    def _with_embedding(self, document: TopicCardDocument, vector: list[float]) -> TopicCardDocument:
        payload = {**document.payload, "embedding": vector, EMBEDDING_SPACE_FIELD: self.embedding_space_id}
        return replace(document, payload=payload)

    def _indexed_result(
        self,
        *,
        item_id: str,
        note: dict[str, Any] | None,
        document_count: int,
        deleted: int,
        usage: dict[str, Any],
        usage_metadata: dict[str, Any],
    ) -> dict[str, Any]:
        result = {
            "item_id": item_id,
            "status": "indexed",
            "documents": document_count,
            "deleted_stale_documents": deleted,
        }
        if usage:
            self._record_embedding_usage(
                item_id=item_id,
                operation=INDEX_BATCH_STAGE,
                usage=usage,
                metadata={
                    "documents": document_count,
                    "embedding_dimension": self.embedding_space.dimension,
                    "embedding_space_id": self.embedding_space_id,
                    **usage_metadata,
                },
            )
            result["embedding_usage"] = usage
        self._record_index_status(item_id=item_id, status="succeeded", note=note, document_count=document_count)
        return result

    def _prepare_index(self, client: LocalIndex, *, recreate: bool) -> set[str]:
        if recreate:
            self.db.queue_index_cleanup(self.cleanup_target, (item["item_id"] for item in self.db.list_items()))
            pending = self.pending_index_cleanup()
            client.recreate_index()
            self.db.complete_index_cleanup(self.cleanup_target, pending)
        else:
            client.ensure_index()
            pending = self.pending_index_cleanup()
            if pending:
                self._delete_queued_items(client, pending)
        return set(pending)

    def _delete_queued_items(self, client: LocalIndex, item_ids: list[str]) -> dict[str, Any]:
        result = client.delete_items(item_ids)
        self.db.complete_index_cleanup(self.cleanup_target, item_ids)
        return result

    def delete_items(
        self,
        items: list[dict[str, Any]] | None = None,
        *,
        delete_all: bool = False,
        pending_only: bool = False,
    ) -> dict[str, Any]:
        client = LocalIndex(paths=self.paths, settings=self.settings)
        with self.index_lock():
            if delete_all:
                self.db.queue_index_cleanup(self.cleanup_target, (item["item_id"] for item in self.db.list_items()))
                pending = self.pending_index_cleanup()
                client.delete_index(ignore_missing=True)
                self.db.complete_index_cleanup(self.cleanup_target, pending)
                return {"status": "deleted", "scope": "all"}
            item_ids = list(dict.fromkeys(str(item["item_id"]) for item in items or []))
            if pending_only:
                pending = set(self.pending_index_cleanup())
                item_ids = [item_id for item_id in item_ids if item_id in pending]
            else:
                self.db.queue_index_cleanup(self.cleanup_target, item_ids)
            result = self._delete_queued_items(client, item_ids) if item_ids else {"deleted": 0}
            return {"status": "deleted", "item_ids": item_ids, "result": result}

    def delete_items_best_effort(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            return self.delete_items(items, pending_only=True)
        except Exception as exc:
            return {
                "status": "failed",
                "item_ids": [str(item["item_id"]) for item in items],
                "error_text": str(exc),
            }
