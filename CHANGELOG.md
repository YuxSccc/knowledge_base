# Changelog

## 0.1.9 - 2026-12-17

### Normalize

- Add defaults to research. Up to 40,000 characters of trimmed source text, the writer reads the source directly using the full V3 research rules. Longer inputs retain resumable extraction and a final merge. Set `KB_NORMALIZE_SINGLE_PASS_CHARS` to change the threshold. `KB_NORMALIZE_CHUNK_CHARS` continues to set the extraction chunk size independently.
- Choose 观点与经验 in Add or use `./kb normalize ITEM_ID --mode insights` for interviews, lectures and articles. The writer reads the full text in one call, including long transcripts. Inputs beyond the model context limit can fail. Library displays the article with Bilibili timestamp links.
- The add-jobs, add-files and normalize APIs accept `normalize_mode`. Opening the database adds the item-level mode with a research default. Retries retain it. Completed V3 notes are skipped. Final runs keep the `stage2_merge` identifier and record the number of text passes.

### Search and Web Console

- SQLite FTS5, Jieba and NumPy now provide local BM25 and exact vector search. The existing fusion and Qwen reranking steps remain. The running KB no longer requires Elasticsearch or Docker Desktop.
- Library supports server-side paging, filters and retry actions. Add shows active jobs and supports resuming failed steps. Unpaged Library API requests retain the prior response format.
- Ask keeps answers, evidence excerpts and source links while dropping large intermediate payloads. Date filters cover whole days in Asia/Shanghai. Settings shows model choices by task and validates changes before saving. Codex works with relocated storage, and importing the ASGI factory leaves the default database closed.
- Codex defaults to `gpt-6.2-sol` with high reasoning effort. API defaults are `qwen3.8-flash` for text and `qwen3.7-flash` for visuals. Saved overrides still apply.

### Upgrade and rollback

- Back up the metadata database before first startup. The one-time Ask history migration discards raw diagnostic payloads while retaining displayed evidence. Install updated dependencies and use SQLite with FTS5 and JSON.
- To reuse a compatible ES index, run `./kb migrate-search` before creating the local index. Otherwise run `./kb index` to build it. Pending ES embedding batches need resubmission. An existing local index stays in place. Rebuild the web bundle and restart the service after active Add jobs finish.
- To roll back, restore the code and web bundle from `v0.1.8` and reconnect the previous ES index. Reconcile items changed after cutover. Recover discarded diagnostics from the pre-upgrade backup.

### Verification

- Passed 321 Python tests and 21 subtests, 17 Chromium tests, the production web build, required environment checks, whitespace checks and Ruff on changed Python files with the test import bootstrap exception. Built the source distribution and rebuilt the wheel from it.
- Six recorded Normalize replays produced 67 cards and skipped repeat submissions. Earlier search migration checks matched 5,088 indexed cards across 907 notes. Background imports run independently of this release.

## 0.1.8 - 2026-12-03

- Bind vector reuse and retrieval to the embedding provider, endpoint, model, and dimension. Pending embedding batches verify the Elasticsearch destination and index UUID before collection. A legacy or mismatched index remains searchable by BM25 with reranking.
- Enable vector search for existing indices by indexing into a new KB_ES_INDEX or running a full ./kb index --recreate. Existing normalized notes can be reused. Legacy embedding batches without a verifiable target are archived and need resubmission. An isolated Elasticsearch 8.15.3 test verified a same-dimension model switch, keyword retrieval before rebuild, and hybrid retrieval after rebuild.
- Verification passed for 230 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.7`. Use the previous release with its original embedding configuration and index. Building under a new index name preserves the previous index for this switch. Avoid collecting newer pending embedding batches with old code.

## 0.1.7 - 2026-12-03

- Keep published extracts and notes during replacements, recover interrupted extraction on retry, and persist Elasticsearch cleanup per target when local notes or items are deleted or replaced. Search filters stale cards and delayed embedding results cannot reinstate invalidated items.
- Opening the database adds a cleanup table. Normal indexing retries queued deletions, and an explicit item ID also works after the local row is gone. Isolated Elasticsearch 8.15.3 verification covered offline deletion, search exclusion, and removal on retry.
- Verification passed for 218 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.6`. Finish any interrupted extraction and drain pending cleanup before reverting if possible. The previous version can read existing local rows but does not process the cleanup queue.

## 0.1.6 - 2026-12-03

- Isolate pending batch collection failures and resume verified Stage1 chunks after sync or batch failures. Per-item process locks keep concurrent Web and CLI callers from submitting the same active work.
- Install the declared filelock dependency. Existing final V3 notes remain usable. Unverified legacy intermediate chunks are regenerated once. A provider accepting a submission before the client persists its ID can still require manual reconciliation after a crash.
- Verification passed for 203 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.5`. The previous version can read final V3 notes and pending batches but may repeat intermediate work.

## 0.1.5 - 2026-12-03

- Write source and extracted image paths in PDF manifests using the shared managed-storage path resolver. PDF extraction now works when the project data directory links to an external volume.
- Existing project-relative manifests and caches remain readable. No data migration or extraction job runs during release.
- Verification passed for 190 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.4`. Manifests use the existing data/items path format. The previous version can still encounter the external path error when rebuilding.

## 0.1.4 - 2026-12-03

- Reconcile current Bilibili parts for every imported video, including collection members. Resume unfinished parts, discover new parts, and report individual failures while continuing with siblings.
- Known single-part members still use the inexpensive permission preflight to skip completed work. Only recognized creator pages can list a whole space. Unsupported collection URLs are rejected.
- Verification passed for 188 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.3`. Existing media, part IDs and collections retain their format.

## 0.1.3 - 2026-12-03

- Report returned extraction, normalization, classification and indexing failures in the Web job and stop downstream steps for the affected item. Other collection members continue through the selected stages.
- Cached successes remain usable. An empty or unavailable-only import has no downstream targets. Job results retain the original stage response and identify the failed item.
- Verification passed for 182 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.2`. Existing notes, files and schema are compatible.

## 0.1.2 - 2026-12-03

- Require exactly one target or --all for delete-item, delete-note and index-delete before resolving items.
- Scripts that intentionally delete the whole library must pass --all. The Web API continues to delete explicitly targeted items.
- Verification passed for 178 tests, the production web build, and the Python wheel and source distribution.
- Roll back the code to `v0.1.1`. Older CLI versions interpret a missing target as all items.

## 0.1.1 - 2026-10-13

### Release scope

- First local release tag for this repository, following the existing `0.1.0`
  package version. The functional changes below were reviewed against commit
  `af2f3b5`; previously committed features are not new changes in this patch.

### Added

- Support Bilibili season collection URLs with pagination and deduplication.
  Imports are restricted to collection members and fail without falling back
  to importing the creator's entire space.

### Fixed

- Preserve project-relative asset paths when `data/` is a symbolic link to
  storage outside the repository.
- Recover completed Tencent Meeting downloads when asset registration failed,
  reusing the video and source metadata on retry.

### Changed

- Default Codex model to `gpt-6.1-sol` with `high` reasoning effort, and update
  settings suggestions and configuration examples.
- Record the release version in `VERSION` alongside Python and frontend package
  metadata. Maintain unreleased changes in the locally ignored
  `docs/release_pending.md`, using the tracked template
  `docs/release_pending.example.md`.

### Configuration and compatibility

- The Codex backend uses `KB_CODEX_MODEL` and `KB_CODEX_REASONING_EFFORT` for both
  normalization and answer synthesis. Stored application settings and explicit
  environment overrides still take precedence over code defaults.
- Existing asset paths remain project-relative (`data/items/...`) after moving
  `data/` behind a top-level directory symlink. No database schema migration or
  storage migration is performed by this release.

### Verification

- `pytest -q`: 172 tests passed during preparation of this patch.
- `npm --prefix web run build`: TypeScript checks and production build passed.
- Python wheel and source distribution builds passed; package version metadata
  was checked for consistency.
- These checks do not establish live Codex model access or completion of any
  background ingestion job. The live model failure below remains unresolved.

### Rollback

- For the reviewed functional changes, the prior source commit is `af2f3b5`
  (package version `0.1.0`). Restoring it requires the operator to retain the
  current data directory and separately review stored application settings.
- If the new model cannot be called, change `KB_CODEX_MODEL` in application
  settings to an account-supported model. Prior successful normalization used
  `gpt-5.6-terra` with `high`; current availability must be verified.
- No remote publication, deployment, service restart or production migration
  is included in local release preparation.

### Known limitation

- Codex CLI 0.146.1 failed to parse the newer model metadata and returned a
  model-not-supported error for `gpt-6.1-sol` with ChatGPT authentication in the
  observed deployment. Upgrade the configured Codex CLI and verify a minimal
  model call before retrying normalization. This release does not bundle or
  upgrade Codex CLI.
