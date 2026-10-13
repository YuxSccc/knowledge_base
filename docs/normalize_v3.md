# Normalize V3

Normalize V3 is the current standard normalize pipeline.

## Pipeline

1. Select extracted text in priority order: `source_text.md`, `transcript.md`, `source_text.txt`, `transcript.txt`, `transcript_sparse.md`.
2. Split full text into chunks and run stage1 text extraction. Outputs are saved under `normalized/stage1_text/chunk_*.md`.
3. For video items, build cached visual artifacts under `extracted/visual/`: scene frame manifest, OCR output, selected frame list, vision notes, and visual cost diagnostics.
4. Run stage2 merge over stage1 notes plus optional visual notes.
5. Parse final V3 Markdown locally into `normalized/structured_note.json`.

Only the final V3 note is written to `normalized_notes` as `succeeded`. Stage outputs are tracked in `normalize_stage_runs`.

Video visual extraction details are documented in
[`visual_enhanced_normalize.md`](visual_enhanced_normalize.md).

## Topic Card Semantics

`topic_cards` remain the only formal retrieval unit.

- `summary`: 100-220 Chinese characters, used by BM25, embedding, rerank, and ask answer context.
- `details`: reading details for frontend evidence drill-down; excluded from embedding/rerank/answer context.
- `tables`: structured reading tables for frontend evidence drill-down; excluded from embedding/rerank/answer context and indexed in BM25 only through low-weight `tables_text`.

Visual source notes, frame IDs, image paths, token usage, and cost estimates are internal diagnostics. They must not appear in user-visible V3 fields.

## Batch Behavior

Normalize has two text backends:

- `openai_compatible`: default. Sync mode uses OpenAI-compatible chat completions; batch mode uses Batch File.
- `codex_subagent`: stage1 text and stage2 merge use local Codex exec calls. Video visual selection/recognition still uses the visual LLM settings.

Relevant settings:

```bash
export KB_NORMALIZE_BACKEND="openai_compatible"   # or codex_subagent
export KB_CODEX_BIN="codex"
export KB_CODEX_MODEL="gpt-6.1-sol"
export KB_CODEX_REASONING_EFFORT="high"
export KB_CODEX_WORKERS="8"
```

OpenAI-compatible batch mode uses Batch File only.

- `stage1_text`, `visual_select`, `visual_recognize`, and `stage2_merge` use separate manifests.
- Different stages and models are not mixed in one manifest.
- Each `normalize --batch` run collects completed batches, advances ready items, submits new stage batches, then exits without polling.
- Video visual LLM work is batchable too: pending visual batches are skipped, completed visual outputs are written back under `extracted/visual/`.
- Stage2 is submitted only when all stage1 chunk notes exist and visual notes have completed or been skipped for non-video items.

Codex batch mode is a local queue. It uses isolated Codex exec calls per item
and writes the same `normalize_stage_runs`/`normalized_notes` records as the
remote backend. It does not create DashScope/OpenAI batch manifests and does not
auto-index the new note; run `./kb index` after reviewing generated output.

## Visual Extraction Defaults

- Scene thresholds: `0.08 -> 0.12 -> 0.18`
- Candidate frame cap: `180` frames per hour
- Per-minute burst cap: `6` frames per minute
- If still over cap, frames are deterministically downsampled by timestamp.
- Moving-screen videos are allowed to degrade to sparse visual sampling; visual
  extraction is not intended to preserve every continuous screen transition.
- OCR workers: `KB_VISUAL_OCR_WORKERS`, default `min(4, cpu_count // 2)`
- OCR text is sharded around `100k` prompt tokens for frame selection.
- Each `100k` shard can select up to `15` frames, with a minimum of `2` for small shards.
