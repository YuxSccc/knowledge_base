# Elasticsearch Retrieval V1

Current formal query flow:

1. `kb normalize` produces Normalize V3 `structured_note.json`.
2. `kb classify-series` writes stable `series` and `organizations` metadata.
3. `kb index` writes one Elasticsearch document per `topic_card`.
4. `kb retrieve` parses natural language into `CanonicalQuery`, runs ES BM25 + dense vector retrieval, merges candidates with RRF, reranks with qwen3-rerank, and returns retrieval artifacts.
5. `kb ask` consumes the retrieval artifact and asks the answer model to synthesize a grounded response.

Answer synthesis is a separate layer. It does not retrieve raw transcript/source text and does not use legacy fallback search.

## Retrieval Unit

The only formal retrieval unit is a Normalize `topic_card`.

Raw transcript, source text, document chunks, Qdrant, SQLite FTS, and RAGFlow are not part of the formal search path. Items without `normalized_notes.status = succeeded` are not queryable. V3 is the current output schema; V2 is accepted only during migration. RRF is only used to merge BM25 and vector candidate lists.

## Elasticsearch Index

Default index:

```text
personal_kb_topic_cards
```

Each ES document uses:

```text
_id = <item_id>::card::<card_index>
```

Important fields:

- `item_id`, `creator`, `organizations`, `source_type`, `series_ids`, `types` are keyword filter fields.
- `published_at` and `published_at_ts` support date filters and tie-break sorting.
- `topic`, `summary`, `details`, `tables_text`, `canonical_terms`, `surface_terms`, `instruments`, `entities`, and `doc_summary` are BM25 text fields.
- `embedding` is a `dense_vector` generated from the topic card's title, creator/date/series metadata, topic, summary, terms, instruments, and entities. V3 `details`, `tables`, and `doc_summary` are excluded from embedding.
- `search_text` is a low-weight debug/helper field, not the main source of ranking.

## Ranking V1

V1 applies parser filters first, retrieves candidates with BM25 and dense vector search, merges candidates with RRF, then reranks with `qwen3-rerank`. The default text analyzer is `smartcn`, provided by Elasticsearch's official `analysis-smartcn` plugin.

- `topic^8`
- `canonical_terms^8`
- `title^6`
- `canonical_title^6`
- `summary^5`
- `details^0.8`
- `tables_text^0.6`
- `instruments^4`
- `entities^4`
- `doc_summary^2`
- `surface_terms^1.5`
- `search_text^0.5`

Rerank and ask answer context use summaries, metadata, and terms. They intentionally do not include full V3 details/tables; those are for frontend evidence drill-down.

`focus_types` are soft boosts on `types`, not hard filters. This avoids dropping relevant cards when the parser is uncertain.

The formal ranking pipeline is:

1. Apply `CanonicalQuery` metadata and time filters.
2. Retrieve BM25 top-30 from the filtered pool.
3. Retrieve vector top-30 from the same filtered pool.
4. Merge candidates with RRF.
5. Send the merged top-30 to `qwen3-rerank`.
6. Group reranked cards by item for display or answer synthesis.

Grouped item sorting is relevance-first for concrete topic queries. Time is only a secondary tie-break unless the query mode is discovery or series-slice without a specific topic.

## Hybrid Retrieval Settings

Dense vector retrieval and rerank are part of the formal retrieval path. The configuration is explicit so the implementation does not hard-code provider defaults.

Default embedding settings:

```bash
export KB_EMBEDDING_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export KB_EMBEDDING_MODEL="text-embedding-v4"
export KB_EMBEDDING_DIMENSION="1024"
export KB_EMBEDDING_BATCH_SIZE="10"
export KB_EMBEDDING_TIMEOUT_SECONDS="60"
```

Default rerank settings:

```bash
export KB_RERANK_URL="https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
export KB_RERANK_MODEL="qwen3-rerank"
export KB_RERANK_TOP_N="30"
export KB_RERANK_TIMEOUT_SECONDS="60"
```

`KB_EMBEDDING_API_KEY` and `KB_RERANK_API_KEY` default to `KB_LLM_API_KEY`. Set them only if the provider, account, or endpoint differs from the chat parser.

Candidate defaults:

```bash
export KB_RETRIEVAL_BM25_CANDIDATES="30"
export KB_RETRIEVAL_VECTOR_CANDIDATES="30"
export KB_RETRIEVAL_RERANK_CANDIDATES="30"
```

The distinction is:

- `KB_RETRIEVAL_BM25_CANDIDATES`: maximum BM25 topic-card candidates before merge.
- `KB_RETRIEVAL_VECTOR_CANDIDATES`: maximum vector topic-card candidates before merge.
- `KB_RETRIEVAL_RERANK_CANDIDATES`: maximum merged candidates sent to rerank.
- `KB_RERANK_TOP_N`: maximum rows returned by the rerank API.

For `qwen3-rerank`, the useful API parameters are `top_n` and `instruct`. In the Beijing native rerank endpoint they are sent under `parameters`, with `query` and `documents` under `input`. `return_documents` is kept as a config flag for model compatibility, but DashScope documents it mainly for `gte-rerank-v2` and `qwen3-vl-rerank`.

`text-embedding-v4` currently rejects embedding batches larger than 10 inputs, so `KB_EMBEDDING_BATCH_SIZE` defaults to 10.

## Chinese Analyzer

The current default is:

```bash
export KB_ES_TEXT_ANALYZER="smartcn"
```

`smartcn` is a baseline improvement over ES `standard` for Chinese because `standard` mostly tokenizes Chinese text into single characters. `smartcn` can segment common Simplified Chinese words, but it is not configurable and does not include a finance/domain synonym dictionary.

Known remaining gaps:

- Domain terms such as `美豆` and `豆粕` may still split poorly.
- Synonyms such as `石油/原油/能源`, `金银/贵金属/黄金白银`, or `美元指数/DXY` are not automatic.
- If this remains a quality bottleneck, evaluate IK analyzer with a small custom finance dictionary. This is separate from dense vector retrieval.

## Query Mapping

`CanonicalQuery` fields map as follows:

- `creators`, `organizations`, `source_types`, `series` -> ES filter
- `creators` are expanded through curated aliases before filtering, so a canonical creator can match platform-specific display names.
- `time_range.gte/lte` -> `published_at_ts` range filter
- `primary_topics` -> main BM25 query text. These are the user's core entities or themes and must drive ranking.
- `secondary_topics` -> lower-weight BM25 expansion terms.
- `intent_terms` -> low-weight intent words such as `观点`, `计划`, `风险`, or `总结`.
- `topics` -> compatibility union of `primary_topics + secondary_topics + intent_terms`.
- empty graded topics -> original user query as BM25 query text. In degraded retrieval, date-only discovery and series queries use the parser's date filters directly.
- `sort` -> applied in declared order; for ordinary topic queries the parser should emit `relevance desc` before `published_at desc`, while latest/series-slice queries may put `published_at desc` first
- `limit_items` / CLI `--limit` -> final grouped item count

Time freshness is applied explicitly:

- `time_range.preset = recent` or `latest` -> hard filter `published_at >= now-45d/d`, then ES `gauss` decay on `published_at` with `scale = 15d`.
- calendar presets are hard filters: `yesterday = now-1d/d..now/d`, `last_week = now-1w/w..now/w`, `this_week = now/w..now`, `this_month = now/M..now`.
- no explicit time range -> ES `gauss` decay on `published_at` with `scale = 90d`.
- explicit `gte/lte` -> range filter only, no extra decay.

Hybrid retrieval must apply the same parser-derived metadata and time filters before vector scoring. Vector top-30 is selected from the schema-filtered candidate pool, not from the full corpus.

`kb retrieve` returns:

- original query
- validated schema and parser artifact
- `retrieval_plan.bm25_request`
- `retrieval_plan.vector_request`
- `retrieval_plan.rrf_candidates`
- `retrieval_plan.rerank_request`
- `es_raw_response.bm25`
- `es_raw_response.vector`
- `rerank_raw_response`
- `bm25_hits`
- `vector_hits`
- normalized card hits
- item-level grouped hits
- `answerability`: `ok` or `no_results`. The current implementation does not
  run parser-topic keyword gating; if ES/vector/rerank return hits, the answer
  layer receives them as retrievable evidence and must still cite only the
  supplied evidence pack.

## Answer Synthesis

`kb ask` is the formal answer path:

1. Run the same `kb retrieve` pipeline.
2. Convert `grouped_hits` into an evidence pack.
3. Send only the evidence pack, `CanonicalQuery`, and `answerability` to the answer model.
4. Return `answer_markdown`, `citations`, the full retrieval artifact, and the raw answer-model response.

API answers use `KB_LLM_MODEL` unless `KB_ANSWER_MODEL` is set. Codex answers
use `KB_CODEX_MODEL`.

```bash
export KB_ANSWER_MODEL="qwen3.8-flash"
export KB_ANSWER_TEMPERATURE="0.2"
export KB_ANSWER_MAX_ITEMS="6"
export KB_ANSWER_MAX_CARDS_PER_ITEM="3"
export KB_ANSWER_TIMEOUT_SECONDS="180"
```

The answer prompt requires:

- Use only evidence pack content.
- Cite substantive claims with `[E1]` style references.
- State uncertainty when retrieval produced no evidence or the evidence is only
  weakly related to the question.
- Separate direct evidence from weakly related background.
- For discovery/series questions, organize by item and publication time.
- For topic questions, synthesize common points, changes, and disagreements across evidence.

This design deliberately keeps answer synthesis downstream of retrieval quality. If `normalize` omitted a detail or retrieval failed to return it, the answer layer must not hallucinate it back.

## Operational Notes

The index mapping records the embedding provider, a fingerprint of the endpoint, the model, and the vector dimension. Changing any of these settings requires rebuilding the full index with `./kb index --recreate` or indexing into a new `KB_ES_INDEX` with `./kb index`. The same migration applies to existing indices created before this metadata was recorded. `--recreate` deletes the existing index before rebuilding. Until the index matches the current settings, retrieval uses BM25 and reranking and reports `retrieval_plan.vector_status = rebuild_required`. Vector search scores only documents marked with the current embedding space. Read credentials also need `view_index_metadata` for vector search. Credentials that can search but receive a 403 for index metadata continue with BM25 and report `metadata_unavailable`. Rotating the embedding API key by itself does not require a rebuild.

Normal indexing writes the current topic cards before deleting stale cards for that item. When Elasticsearch is available and an item no longer has a supported normalized note, indexing removes its existing cards.

`./kb index --batch` uses the OpenAI-compatible Batch File API. It collects compatible completed batches before submitting new requests for stale or missing cards. `./kb index --collect-only` collects compatible batches without submitting requests. `./kb index --batch --recreate` rebuilds the index and submits fresh requests.

Each batch is tied to its embedding settings and its Elasticsearch endpoint, index name, and index UUID. An incompatible batch stays in `data/tool_cache/index_batches/pending` and does not block submissions for the current target. Restoring the original settings and index allows collection to resume for items that are still current. Local invalidation and index deletion skip the affected items. If the original index was replaced outside `kb`, archive its obsolete manifests and submit again for the new index. Legacy manifests without a verifiable destination are archived in `completed` without contacting the provider or applying the results. Resubmit the affected items to apply fresh embeddings.

Deleting a note or item records a cleanup request for its Elasticsearch target in SQLite. Local deletion can finish while Elasticsearch is offline. Search excludes deleted items, and a later index run retries the cleanup. Use `./kb index-delete <item_id>` to retry it explicitly, including after deleting the local item.
