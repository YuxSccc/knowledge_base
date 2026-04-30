# Visual-enhanced Normalize Probe

This is a probe design, not the formal normalize pipeline yet.

## Goal

Use screenshots only when they add information that ASR text cannot reliably preserve:

- financial tables
- model sheets
- valuation scenarios
- transaction logs
- market-state tables
- charts with material numeric labels

Plain text slides, repeated UI frames, empty desktop frames, and one-off numbers should not be sent to vision models.

## Current Probe Flow

1. Extract scene-change frames from the source video.
2. Run local OCR over every candidate frame.
3. Send compact OCR summaries to `qwen3.5-flash` for cheap frame selection.
4. Send only selected images to `qwen3.5-flash` vision extraction.
5. Pass visual extraction text into the second-stage normalize merge.

The visual model output is supplemental evidence. It does not replace ASR. If visual extraction conflicts with ASR, the merge prompt must mark the conflict instead of silently overwriting.

## Cost Control

`qwen3.5-flash` pricing has a higher tier once a single request exceeds 128K input tokens. To avoid that:

- OCR selection requests are sharded around `100k` prompt tokens.
- Each full-size shard can select at most `15` images.
- Smaller shards scale their quota down proportionally.
- A 10k-token shard still gets a minimum quota of `2` images so small but important documents are not starved.
- Final selections are globally deduplicated by duplicate group.

This keeps the OCR-selection step near the cheaper tier while still allowing image-heavy videos to select more frames.

## Output Policy

The final normalized content is intended for users and search indexing. Therefore it should not contain internal visual debug labels such as:

- `[visual frame 187]`
- `Visual Frame 187`
- local image paths
- screenshot candidate filenames

If visual provenance is needed, keep it in a separate internal/debug section such as `Visual Source Notes`, and exclude that section from search indexing and user-facing answer text.

## Merge Rules

Visual tables may be included in topic cards only when:

- the original screenshot visibly contains a table or chart,
- the extraction readability is `high` or `medium`,
- the table materially improves understanding,
- the table preserves the original row/column meaning,
- units are explicit or clearly stated as uncertain,
- repeated frames are collapsed to the clearest representative.

Do not create new "pretty" tables from scattered facts. If the screenshot does not contain a table, the merge can use the extracted numbers in details, but should not invent a table.

## Current Probe Scripts

- `scripts/probe_video_scene_ocr.py`
- `scripts/probe_flash_select_visual_frames.py`
- `scripts/probe_flash_vision_selected_frames.py`
- `scripts/probe_merge_with_visual_notes.py`

