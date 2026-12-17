# Normalize V3

Normalize V3 is the current standard normalize pipeline.

## Choosing a mode

Add defaults to **投研资料** (`research`). Select **观点与经验** (`insights`) for talks, interviews or personal accounts. Each submission applies its choice to all files and collection members. The CLI accepts `./kb normalize ITEM_ID --mode insights`. The optional API field is `normalize_mode` on `/api/add-jobs`, `/api/add-files` and `/api/normalize`. Items retain their mode across retries. Existing rows default to `research` when the database first adds `items.normalize_mode`.

Completed V3 notes are skipped before selecting a text path. A new threshold or mode choice does not regenerate those notes, relabel them or require reindexing.

## Research

1. Read the first available file in this order — `source_text.md`, `transcript.md`, `source_text.txt`, `transcript.txt`, `transcript_sparse.md`. Count characters after trimming the outer whitespace. Retain timestamps. The count excludes prompt instructions and visual notes.
2. Up to and including `KB_NORMALIZE_SINGLE_PASS_CHARS` (default 40,000), send the full source directly to the V3 writer. No stage1 files are created or read.
3. For longer sources, extract text notes in chunks under `normalized/stage1_text/chunk_*.md`. `KB_NORMALIZE_CHUNK_CHARS` controls extraction size independently (default 48,000). Even a single extraction chunk still goes through a subsequent merge. Retries can reuse verified chunks.
4. The final prompt shares the same editorial rules, metadata inference, evidence handling, summary requirements and V3 output template across both paths. Only the input-specific instructions and the source section differ.

## Insights

The writer always reads the full text in a single call. For video, it prefers `transcript_sparse.md` where available. This groups adjacent timestamps and retains the speech. A source that exceeds the provider's context limit can fail. KB does not silently trim it or fall back to chunk extraction.

The writer selects distinctive observations, first-hand details and counterexamples and may omit secondary topics. The local parser maps the lead to `doc_summary`, each section heading to a topic, its first paragraph to `summary` and subsequent paragraphs to `details`. The V3 note carries `normalize_mode: insights` for the Library reader. Library links Bilibili timestamps to the original video.

## Common behavior

Both modes use the configured text backend and reasoning settings. Video tasks independently prepare [optional visual evidence](visual_enhanced_normalize.md). Only the final parsed V3 note in `normalized/structured_note.json` is stored in `normalized_notes` with status `succeeded`.

The final writing call keeps the existing `stage2_merge` identifier for sync, Codex queue and remote Batch File jobs. Read `normalize_stage_runs.metadata_json.text_passes` on new final calls to distinguish direct writing (1) from a merge (2). A two-pass item may use several extraction calls. Visual processing and indexing are counted separately.

## Topic Card Semantics

`topic_cards` remain the only formal retrieval unit.

- `summary` is the first paragraph for insights. Research summaries target 100–220 Chinese characters. BM25, embedding, rerank and Ask use this field.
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
export KB_CODEX_MODEL="gpt-6.2-sol"
export KB_CODEX_REASONING_EFFORT="high"
export KB_CODEX_WORKERS="8"
```

OpenAI-compatible batch mode uses Batch File only.

- `stage1_text`, `visual_select`, `visual_recognize`, and `stage2_merge` use separate manifests.
- Different stages and models are not mixed in one manifest.
- Each `normalize --batch` run collects completed batches, advances ready items, submits new stage batches, then exits without polling.
- Video visual LLM work is batchable too: pending visual batches are skipped, completed visual outputs are written back under `extracted/visual/`.
- Final writing waits for all required chunk notes and completion or skipping of the visual stage.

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
