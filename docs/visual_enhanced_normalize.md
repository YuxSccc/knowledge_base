# Visual-Enhanced Normalize

Visual enhancement is part of the formal Normalize V3 pipeline for video items.
It is not a replacement for ASR text. It supplies supplemental evidence that can
recover important tables, charts, model sheets, and slide numbers that ASR cannot
capture reliably.

## Pipeline

1. `kb extract` creates local visual artifacts under `extracted/visual/`.
2. Scene-change frames are extracted by `ffmpeg` and capped by duration.
3. Every candidate frame is OCR'd locally with Tesseract.
4. `normalize --batch` sends compact OCR summaries to the visual selection model.
5. Selected frames are sent to the visual recognition model.
6. The final writer combines `vision_notes.md` with the full text for direct writing or with extracted notes for longer research materials.

The final `structured_note.json` must not expose frame IDs, image paths, token
usage, or visual source debug labels. Those remain internal diagnostics.

## Cost Control

- OCR selection requests are sharded around `100k` prompt tokens.
- A full-size shard can select at most `15` frames.
- Smaller shards scale their quota down, with a minimum of `2` frames.
- Final selections are deduplicated before vision recognition.
- Candidate frames are capped before OCR/LLM:
  - default global cap: `180` frames per hour,
  - default local burst cap: `6` frames per minute,
  - caps are applied with deterministic timestamp downsampling, not random
    sampling.
- OCR sent to the selection model is compacted to high-signal lines. Full image
  paths, long OCR prefixes, WPS/menu/footer noise, and repeated low-value lines
  are not included in the LLM prompt.

This keeps visual selection bounded for moving-screen videos. When a video is
not slide-like and scene changes continuously, visual processing intentionally
degrades to sparse sampling instead of trying to preserve every transition.

## Frame Extraction Defaults

- Scene thresholds: `0.08 -> 0.12 -> 0.18`
- Candidate frame cap: `180` frames per hour
- Per-minute burst cap: `6` frames per minute
- If still over cap, frames are deterministically downsampled by timestamp.
- OCR workers: `KB_VISUAL_OCR_WORKERS`, default `min(4, cpu_count // 2)`

`kb extract` runs item-by-item. `ffmpeg` and OCR already use multiple CPU cores,
so the CLI does not expose item-level extract parallelism.

## Merge Rules

Visual evidence may enter a topic card only when it improves the text-derived
note and remains consistent with the text context.

Tables should be included only when they would make sense in a research report:

- the screenshot visibly contains a table or chart,
- extraction readability is high or medium,
- rows and columns preserve the original meaning,
- units are explicit or marked uncertain,
- repeated frames are collapsed to the clearest representative.

Do not create decorative tables from scattered facts. If the screenshot contains
useful one-off numbers, put them in `details` instead of inventing a table.

## Indexing Policy

V3 `topic_cards.summary` remains the primary retrieval and answer context.
`details` and `tables` are for frontend evidence drill-down.

- Embedding excludes `details` and `tables`.
- Rerank excludes full `details` and `tables`.
- Ask answer context excludes full `details` and `tables`.
- BM25 may index `details` and `tables_text` at low weight.
