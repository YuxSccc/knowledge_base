# Configuration

For a first installation, see [安装与首次导入](installation.md). The optional
[environment template](../.env.example) uses Bash `export` commands. Copy it to
`.env`, edit the values you need and run `source ./.env` before launching KB
in that terminal. KB does not load this file automatically.

This project reads runtime configuration from two places:

1. Environment variables.
2. Web Console Settings stored in SQLite for the small set of runtime fields
   exposed in the Settings page.

SQLite settings take precedence over environment variables and built-in defaults.
Save changes validates edits and resets together before committing them and
reloading the running backend. Reset removes a stored override on the next save.
The backend leaves `os.environ` unchanged.

The console sends `PUT /api/settings` with a `changes` object. Use strings to
set fields and JSON null to remove stored overrides. For example,
`{"changes":{"KB_ANSWER_TIMEOUT_SECONDS":"180","KB_ANSWER_MODEL":null}}`
sets the timeout and removes the stored answer model. The individual POST and
DELETE endpoints remain available. The same validation applies to both paths.

Query-parser catalog overrides, developer toggles and source-specific advanced
flags remain environment- or file-based configuration.

## Source Authentication

### Bilibili

Bilibili video import uses BBDown. The BBDown binary defaults to the bundled
cache location under `data/tool_cache/bbdown/`, or to `KB_BBDOWN_PATH` when set.

Supported login flows:

- CLI: `./kb login-bilibili`
- Web Console: Settings → Connections → Bilibili → QR Login

The Web Console QR login calls Bilibili's web QR API and writes a BBDown-style
`BBDown.data` cookie file. The Bilibili status check verifies whether the cookie
file has the required keys and, when online checking is enabled, calls the
Bilibili nav endpoint to confirm the cookie is still accepted.

Bilibili import performs an account-aware preflight with that cookie before
downloading media. Free videos and paid/charging/course videos playable by the
current account continue to BBDown; videos or courses without current-account
permission are marked skipped and are not downloaded. Direct course URLs such as
`https://www.bilibili.com/cheese/play/ep...` are supported, and space-page
imports try to rewrite lesson entries to their cheese URLs before permission
checking.

Useful variables:

```bash
export KB_BBDOWN_PATH="/path/to/BBDown"
```

### ZSXQ

Knowledge Planet requires an access token and user agent. Tokens expire
frequently, so the Web Console Settings page provides a status check.

Useful variables:

```bash
export KB_ZSXQ_ACCESS_TOKEN="..."
export KB_ZSXQ_USER_AGENT="..."
```

The same values can also be stored in `.zsxq_credentials.json` for local use.

## LLM And Retrieval

Core chat/parser/normalize settings:

```bash
export KB_LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export KB_LLM_API_KEY="..."
export KB_LLM_MODEL="qwen3.8-flash"
export KB_LLM_TEMPERATURE="0.0"
export KB_LLM_TIMEOUT_SECONDS="600"
```

Normalize backend settings:

```bash
export KB_NORMALIZE_BACKEND="openai_compatible"  # or codex_subagent
export KB_NORMALIZE_SINGLE_PASS_CHARS="40000"
export KB_NORMALIZE_CHUNK_CHARS="48000"
export KB_CODEX_BIN="codex"
export KB_CODEX_MODEL="gpt-6.2-sol"
export KB_CODEX_REASONING_EFFORT="high"
export KB_CODEX_WORKERS="8"
```

`openai_compatible` uses the configured chat API and Batch File support.
`codex_subagent` uses local Codex exec calls for `stage1_text` and
`stage2_merge`. Visual stages still use the visual LLM model settings below.

For research, `KB_NORMALIZE_SINGLE_PASS_CHARS` is the inclusive character limit for direct writing. Longer inputs use extraction chunks sized by `KB_NORMALIZE_CHUNK_CHARS` followed by a merge. Insights always uses one writing call with the entire source. See [Normalize V3](normalize_v3.md) for input selection, counting and retry behavior.

Set `KB_ANSWER_BACKEND` independently. The default `openai_compatible` backend
uses `KB_LLM_MODEL` unless you set `KB_ANSWER_MODEL`. With `codex_subagent`,
answers and Codex normalization share `KB_CODEX_MODEL` and
`KB_CODEX_REASONING_EFFORT` under Settings → Models. Tasks previews backend
and model selections. The API answer model under Advanced remains independent.
Query parsing uses the API text model unless `KB_QUERY_PARSER_MODEL` is set
in the environment.

Embedding and rerank default to `KB_LLM_API_KEY` unless their own API keys are
set:

```bash
export KB_EMBEDDING_MODEL="text-embedding-v4"
export KB_EMBEDDING_DIMENSION="1024"
export KB_EMBEDDING_BATCH_SIZE="10"
export KB_RERANK_MODEL="qwen3-rerank"
export KB_RERANK_TOP_N="30"
```

Search runs in the KB process. It uses SQLite with FTS5 and JSON support,
Jieba and NumPy. The index is `data/search.sqlite`. See [retrieval operations](retrieval.md#operations)
for the one-time import of an existing Elasticsearch index, rebuilding after
changing embedding settings and backup guidance.

Only `./kb migrate-search` reads the old `KB_ES_URL`, `KB_ES_INDEX`,
`KB_ES_API_KEY`, `KB_ES_USERNAME`, `KB_ES_PASSWORD` and `KB_ES_TIMEOUT_SECONDS`.
Saved settings take precedence over environment values. The importer defaults
to `http://127.0.0.1:9200` and `personal_kb_topic_cards`.

## Visual Normalize

Video visual extraction is controlled by local extraction settings and visual LLM
settings:

```bash
export KB_VISUAL_ENABLED="1"
export KB_VISUAL_OCR_WORKERS="2"
export KB_VISUAL_SCENE_THRESHOLDS="0.08,0.12,0.18"
export KB_VISUAL_MAX_FRAMES_PER_HOUR="180"
export KB_VISUAL_MAX_FRAMES_PER_MINUTE="6"
export KB_VISUAL_FRAME_SELECTION_MODEL="qwen3.7-flash"
export KB_VISUAL_VISION_MODEL="qwen3.7-flash"
```

`extract` only creates local visual artifacts and OCR caches. Frame selection and
vision recognition are normalize stages and can run through Batch File mode.

## ASR

```bash
export KB_ASR_MODEL="turbo"
export KB_ASR_DEVICE="cuda"
export KB_ASR_COMPUTE_TYPE="float16"
export KB_ASR_BEAM_SIZE="5"
export KB_ASR_VAD_FILTER="1"
export KB_SPARSE_TIMESTAMP_SECONDS="30"
```

Use `KB_ASR_MODEL=large-v3` when quality matters more than runtime.
