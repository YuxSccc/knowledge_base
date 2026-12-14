# Local hybrid retrieval

The KB process uses `data/search.sqlite` for retrieval. `data/meta.sqlite` holds
normalized notes, settings, history and per-item processing state. Both files
follow the project's data directory, including when it is a symlink.

## Retrieval and ranking

Each successful V2 or V3 topic card has a stable ID
`<item_id>::card::<card_index>`. One transaction replaces all cards, FTS5 rows
and float32 vectors for an item. WAL readers can continue querying the prior
snapshot during a write. The Web Console and CLI serialize index mutations with
the same lock. The Library list reads the metadata database alone.

1. The remote parser produces a `CanonicalQuery`. Creator aliases and organizations
   form a union. Source type, series, pending deletions and dates further restrict
   both candidate pools. Dates use Asia/Shanghai calendar boundaries. Explicit
   bounds override date presets.
2. Jieba segments Chinese query and card text using search mode with HMM disabled.
   FTS5 scores matching terms using BM25. Each topic group contributes its best
   weighted field score. A primary topic requires a lexical match. If the parser
   supplies no graded terms, the original question becomes the lexical query.
   A date-only discovery or series question can use its filters alone when
   vectors are unavailable.
3. NumPy computes exact cosine similarity for the same eligible set in batches.
   Only the winning cards need their full display payload loaded. Both
   channels use a single read snapshot. Vector values stay out of the results.
4. Each channel contributes up to 30 cards by default. Reciprocal rank fusion
   adds `1 / (60 + rank)` across channels and keeps the best 30 unique cards.
   Rerank receives the question and the candidates' titles, author, date, series,
   topics, summaries and terms. If reranking fails, KB keeps the fused order.
5. KB groups cards by item. The web default is five items. The normal card limit
   is three per item, raised to twelve for single-item or series-slice summaries.
   The answer model receives the selected evidence and query context. Full
   transcripts and source text are excluded.

| BM25 fields | Primary topics | Secondary topics | Intent |
| --- | ---: | ---: | ---: |
| Topic, standard terms, titles | 8 | 3 | 1 |
| Card summary | 5 | 2 | 1 |
| Other terms, instruments, entities, details, tables and document summary | 0.8 | 0.5 | 0.5 |

A focus type match adds 1.5 before time decay. With no date range, the lexical
score halves at 90 days. Recent and latest filter to the past 45 calendar days
and use a 15-day half-life. Explicit ranges and other calendar presets skip
decay. The parser's sort order controls lexical ranking. Discovery and series
slices prefer recent items when grouping.

## Settings and diagnostics

`KB_RETRIEVAL_BM25_CANDIDATES` and `KB_RETRIEVAL_VECTOR_CANDIDATES` limit each
channel. `KB_RETRIEVAL_RERANK_CANDIDATES` limits how many merged cards leave the
machine. `KB_RERANK_TOP_N` controls how many results the provider returns.
See [model settings](configuration.md) for cloud configuration.

`./kb retrieve "黄金期权" --limit 5` exercises query parsing, embedding and
reranking without asking for an answer. Inspect `retrieval_plan.engine`,
`vector_status`, `rerank_status`, `rrf_candidates`, `bm25_hits`, `vector_hits`
and `grouped_hits`. The web history stores compact results and cited summaries.
Deletion and extraction now report `index_cleanup` in place of `es_cleanup`.

## Operations

- **New library.** Install the Python dependencies, check them with
  `python scripts/check_environment.py --required-only`, then run `./kb index`.
  This embeds new or changed items and reuses current items. Query parsing,
  embedding, reranking and answer generation retain their configured providers.
- **Existing Elasticsearch library.** Pause imports and finish pending embedding
  batches in the previous version. Back up metadata. Keep ES running and run
  `./kb migrate-search` before starting a local index. The importer uses the old
  connection settings, compares the embedding identity and all current card
  payloads, checks vector shape and values, and validates the staged database.
  It reuses existing embeddings and refuses to overwrite an existing file.
  A stale or incomplete source must be reconciled or rebuilt. After validation,
  start KB, verify Library counts and retrieval, and stop the KB ES container.
  Retain it if rollback is needed. New changes are written only to SQLite.
- **Model changes.** The embedding provider, endpoint identity, model and dimension
  must match. With a mismatch, retrieval continues with BM25 and reranking,
  reporting `rebuild_required`. Rotating a key alone does not change identity.
  `./kb index --recreate` clears the index and requests fresh embeddings for all
  supported items. Budget for those requests before using it.
- **Batch and deletion.** `./kb index --batch` collects compatible pending results
  before submission. `./kb index --collect-only` only collects. Batches record the
  embedding identity, local index UUID, note timestamp and per-item generation.
  Older ES manifests are archived without applying their output. Resubmit those
  items if needed. Pending deletions are excluded during retrieval and retried
  on the next index operation or with `./kb index-delete <item_id>`.
- **Backup and recovery.** Pause KB writers and use SQLite's backup API for both
  databases. Copying a live database file alone can miss WAL pages. Preserve the
  original data directory, including assets and notes. An intact search index
  can repair interrupted metadata publication via `./kb index`. Missing or
  stale items may incur embedding charges. A rollback to ES needs the old code,
  the corresponding ES index and a matching metadata snapshot. Reconcile any
  post-migration edits before switching back.
