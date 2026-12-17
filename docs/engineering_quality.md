# Engineering Quality Notes

This project is still pre-release. Compatibility with old CLI behavior is not a
goal; correctness, explicit state, and maintainability are.

## Current Formal Pipeline

1. `add` creates raw assets and source metadata.
2. `extract` rebuilds local extracted artifacts from raw assets.
3. `normalize` writes V3 notes directly or extracts and merges longer research materials.
4. `classify-series` writes user-facing series and organization metadata.
5. `index` writes topic cards, FTS5 terms and vectors to `data/search.sqlite`.
6. `retrieve` and `ask` use BM25, exact cosine similarity, RRF and reranking.

There is no formal transcript/source-text fallback search path.

## Design Rules

- Do not hide missing data with fallback behavior. Missing normalized notes,
  missing visual artifacts, or failed stage outputs should be visible as state.
- Keep raw/extracted/normalized/indexed stages separate. Intermediate outputs
  must not be marked as final normalized notes.
- Batch stages are independent. `stage1_text` and visual stages can advance in
  parallel for long research. The final writer waits for the required visual
  work and uses the full text directly when extraction is unnecessary.
- `extract` is item-serial by design. `ffmpeg`, OCR, and ASR already consume
  multiple CPU/GPU resources internally.
- `topic_cards.summary` is the primary retrieval and answer context. `details`
  and `tables` are for evidence drill-down.

## Known Hotspots

- `normalize.py` is still too large and mixes orchestration, batch file I/O,
  sync execution, stage state, and persistence. Prompt rendering and text chunk
  utilities have been moved into `personal_kb.normalization`, but the batch
  scheduler/state machine still needs a dedicated module before adding more
  normalize stages.
- `visual_extraction.py` mixes local frame/OCR work, batch request construction,
  sync visual calls, and markdown rendering. Split local extraction from LLM
  visual interpretation.
- `retrieval/search.py` is now a thin orchestration layer. SQL filtering and retrieval
  live in `retrieval/query_builder.py`. The BM25/vector merge, rerank application,
  grouping and answerability checks live in `retrieval/ranking.py`.
  Future ranking experiments should happen in those focused modules, not in the
  service entrypoint.
- `server.py` currently holds most web API routes in one factory. Split route
  groups by library, add, ask, settings, and pipeline status if the API grows.
- Source ingestors still contain some source-specific workflow and metadata
  policy in the same files. This is acceptable for now, but new sources should
  keep source metadata mapping explicit and avoid query/search coupling.

## Recent Hardening

- Removed item-level `extract --workers`; users now control only OCR worker
  count through `KB_VISUAL_OCR_WORKERS`.
- Fixed normalize batch orchestration so pending `stage1_text` does not block
  visual submission, and pending visual stages do not block `stage1_text`.
- Replaced obsolete visual probe documentation with the formal V3 visual
  enhancement document.
- Keep Elasticsearch access confined to the one-time importer in
  `personal_kb.retrieval.migrate`.
- Split hybrid retrieval query construction and ranking/grouping helpers out
  of `retrieval/search.py`.
- Moved normalize prompt construction and text chunk/input selection into
  `personal_kb.normalization` without changing `NormalizationService` behavior.
- Moved normalize OpenAI-compatible chat and Batch File HTTP calls into
  `normalization/llm_client.py`; `NormalizationService` keeps compatibility
  wrapper methods for existing tests and scripts.

## Suggested Next Refactors

1. Continue splitting `normalize.py` into:
   - `normalization/orchestrator.py`
   - `normalization/batch.py`
   - `normalization/state.py`
   - `normalization/persistence.py`
2. Split `visual_extraction.py` into:
   - `visual_local.py`
   - `visual_batch.py`
   - `visual_render.py`
3. Add a batch dry-run command that reports staged requests, estimated prompt
   size, and blockers without submitting remote jobs.
4. Add explicit prompt-size guards for stage2 merge before remote submission.
