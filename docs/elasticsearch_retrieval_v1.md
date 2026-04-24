# Elasticsearch Retrieval V1

Current formal query flow:

1. `kb normalize` produces Normalize V2 `structured_note.json`.
2. `kb classify-series` writes stable `series` and `organizations` metadata.
3. `kb index` writes one Elasticsearch document per `topic_card`.
4. `kb retrieve` parses natural language into `CanonicalQuery`, builds an ES BM25 request, and returns retrieval artifacts.

Answer synthesis is intentionally not implemented yet.

## Retrieval Unit

The only formal retrieval unit is a Normalize V2 `topic_card`.

Raw transcript, source text, document chunks, Qdrant, SQLite FTS, RRF, and RAGFlow are not part of the formal search path. Items without `normalized_notes.status = succeeded` and `schema_version = 2` are not queryable.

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
- `topic`, `summary`, `details`, `canonical_terms`, `surface_terms`, `instruments`, `entities`, and `doc_summary` are BM25 text fields.
- `search_text` is a low-weight debug/helper field, not the main source of ranking.

## Ranking V1

V1 uses BM25 only:

- `topic^5`
- `canonical_terms^5`
- `title^4`
- `canonical_title^4`
- `summary^3`
- `details^3`
- `instruments^3`
- `entities^3`
- `doc_summary^2`
- `surface_terms^1.5`
- `search_text^1`

`focus_types` are soft boosts on `types`, not hard filters. This avoids dropping relevant cards when the parser is uncertain.

## Query Mapping

`CanonicalQuery` fields map as follows:

- `creators`, `organizations`, `source_types`, `series` -> ES filter
- `time_range.gte/lte` -> `published_at_ts` range filter
- `topics` -> BM25 query text
- empty `topics` -> original user query as BM25 query text
- `sort` with `published_at` -> `_score` first, then date tie-break
- `limit_items` / CLI `--limit` -> final grouped item count

`kb retrieve` returns:

- original query
- validated schema and parser artifact
- ES request body
- ES raw response
- normalized card hits
- item-level grouped hits

## Operational Notes

`kb index --recreate` deletes and recreates the ES index before indexing. Normal indexing deletes old topic card docs for each item before writing the current set, so changed card counts do not leave stale documents.

Deletion commands remove ES docs by `item_id` before local note or item deletion. ES connection errors are surfaced instead of falling back to hidden local search.
