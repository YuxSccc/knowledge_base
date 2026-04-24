# Personal Knowledge Base

个人投研知识库工具。当前项目仍在开发中，不保留旧命令兼容。

正式链路：

1. `add` 采集原始来源并抽取文本。
2. `normalize` 用云端模型生成模板化 Markdown，再由本地 parser 转成 `structured_note.json`。
3. `classify-series` 给 normalized note 回填稳定 `series` / `organizations` 元数据。
4. `index` 把 Normalize V2 `topic_cards` 同步到 Elasticsearch。
5. `retrieve` 调用远程 query parser 和 Elasticsearch BM25 retrieval，输出检索 artifact。

当前不实现自然语言最终回答。LLM answer synthesis 会在检索质量稳定后再接入。

## 支持来源

- `bilibili_video`
  - 单视频 URL
  - 作者空间页 URL
  - 自动统一 `BV / av` 去重
  - BBDown 自动下载到 `data/tool_cache/bbdown/`
  - 未登录导致试看片段时，会按源视频时长与实际音频时长校验并报错

- `zsxq_talk`
- `zsxq_pdf_document`
  - 支持知识星球 group 链接
  - 当前内置 `https://wx.zsxq.com/group/51112284418814`
  - 抓取文件名包含 `Weekly Wrap` 的 PDF
  - 抓取加权长度 `>= 1200` 的长文 talk
  - 中文按 `1`，英文和数字按 `0.5`，符号不计
  - 首次同步默认回看最近 180 天，后续按同步点增量回看并保留 7 天 overlap

- `xiaohongshu_live_replay`
  - 支持小红书直播回放分享链接
  - 使用 vendored downloader：[`vendors/xhs_replay_downloader`](/home/yux/github/personal_knowledge_base/vendors/xhs_replay_downloader)

- `tencent_meeting_recording`
  - 支持 Chrome DevTools 复制的 `Copy as cURL (bash)`
  - 用 curl 中的 Cookie/Header 下载录制
  - 从 URL 解析会议录制时间、会议号、片段序号和视角变体
  - 标题、作者、组织通过交互补充

- 本地文档
  - `pdf`
  - `md / markdown`
  - `txt`
  - 支持单文件或目录递归导入
  - 本地文档按文件 sha256 去重

## 安装

要求：

- Python `>= 3.10`
- `ffmpeg`
- `ffprobe`
- GPU 可选，但 ASR 建议使用 GPU

安装：

```bash
pip install -e .
```

## 目录

- `data/meta.sqlite`: 主数据库
- `data/items/<item_id>/raw/`: 原件与来源元数据
- `data/items/<item_id>/extracted/`: 转写或文本抽取结果
- `data/items/<item_id>/normalized/`: `model_note.md`、`structured_note.json` 和 `raw_model_output.json`
- `data/tool_cache/`: BBDown、normalize batch 等工具缓存
- `exports/`: 手工导出的可读文本，非正式检索输入

`data/qdrant` 已从当前架构移除。正式检索不再使用本地 Qdrant、SQLite FTS、RRF 或 transcript fallback。

## CLI

查看命令：

```bash
./kb --help
```

当前命令：

- `add`
- `batch-add`
- `login-bilibili`
- `export`
- `list-up`
- `show-item`
- `normalize`
- `classify-series`
- `index`
- `index-delete`
- `retrieve`
- `delete-note`
- `delete-item`

## 导入

Bilibili 单视频：

```bash
./kb add "https://www.bilibili.com/video/BV1DpATzhEni"
```

Bilibili 作者空间页：

```bash
./kb add "https://space.bilibili.com/1039025435"
```

Bilibili 登录：

```bash
./kb login-bilibili
```

小红书直播回放：

```bash
./kb add "<小红书直播回放分享链接>"
```

知识星球：

```bash
export KB_ZSXQ_ACCESS_TOKEN="..."
export KB_ZSXQ_USER_AGENT="..."
./kb add "https://wx.zsxq.com/group/51112284418814"
```

腾讯会议录制：

```bash
./kb add
```

然后粘贴 `Copy as cURL (bash)` 的内容，以空行结束。

本地文件或目录：

```bash
./kb add "notes.pdf"
./kb add "docs/"
```

批量导入：

```bash
./kb batch-add batch_add_data/zhiyi_tencent_replay
```

## Normalize

`normalize` 会读取 `extracted` 内容和仓库根目录 `prompt`，生成：

- `data/items/<item_id>/normalized/model_note.md`
- `data/items/<item_id>/normalized/structured_note.json`
- `data/items/<item_id>/normalized/raw_model_output.json`
- `normalized_notes` 数据库记录

Normalize V2 约束：

- LLM 输出严格 Markdown，不直接输出 JSON
- 本地 parser 将 Markdown 转换为 `schema_version: 2` 的 `structured_note.json`
- `topic_cards` 是唯一的文档子项，后续搜索以 topic card 为核心
- 旧版 `theses / predictions / risks / methods / knowledge_points / key_facts` 并列结构已移除
- 缺少 `schema_version: 2` 的旧 note 视为过期，下次 normalize 会重跑覆盖

V2 核心结构：

```json
{
  "schema_version": 2,
  "canonical_title": "",
  "doc_description": "",
  "doc_summary": "",
  "source_shape": "deep_dive | roundup | meeting | lecture | news_reaction | mixed | unknown",
  "coverage_density": "deep | broad | balanced | shallow | unknown",
  "primary_topics": [],
  "canonical_terms": [],
  "surface_terms": [],
  "topic_cards": [
    {
      "topic": "",
      "types": [],
      "summary": "",
      "details": [],
      "canonical_terms": [],
      "surface_terms": [],
      "instruments": [],
      "entities": [],
      "time_horizon": "",
      "evidence_refs": []
    }
  ]
}
```

同步模式：

```bash
./kb normalize "https://www.bilibili.com/video/BV1DpATzhEni"
./kb normalize item_44f156d20fefb8ba
./kb normalize
```

Batch mode：

```bash
./kb normalize --batch
```

Batch 行为：

- 只在显式 `--batch` 时使用 batch file
- 每次执行会先收集已完成 batch 的结果
- 未完成 batch 不轮询、不重复提交
- 已有 V2 成功 note 的 item 会跳过；V1 note 会重跑

## Series

`classify-series` 是独立 metadata 流程，不属于 normalize 本身。

```bash
./kb classify-series
./kb classify-series item_44f156d20fefb8ba
```

它会回写：

- `structured_note.json`
- `normalized_notes.note_json`

字段示例：

```json
{
  "series": [{"id": "weekly_wrap", "name": "WEEKLY WRAP", "organization_name": "地平线"}],
  "organizations": ["地平线"]
}
```

当前 classifier 只包含启动阶段的临时硬编码逻辑。长期目标是替换成独立 LLM classifier：读取 item meta 和 normalized summary，再根据用户预设 series description 打 tag。单个 item 可以属于多个 series。

## Elasticsearch Retrieval

配置：

```bash
export KB_ES_URL="http://127.0.0.1:9200"
export KB_ES_INDEX="personal_kb_topic_cards"
```

可选：

```bash
export KB_ES_API_KEY="..."
export KB_ES_USERNAME="elastic"
export KB_ES_PASSWORD="..."
export KB_ES_TIMEOUT_SECONDS="30"
```

同步：

```bash
./kb index
./kb index "Ariston"
./kb index item_44f156d20fefb8ba
./kb index --recreate
```

删除 ES 索引文档：

```bash
./kb index-delete item_44f156d20fefb8ba
./kb index-delete --all
```

Elasticsearch 正式检索只索引 Normalize V2 `topic_cards`，不包含 transcript 或 source_text fallback。

每个 topic card 是一条 ES document。主要字段包括：

- `item_id`
- `title`
- `canonical_title`
- `creator`
- `organizations`
- `source_type`
- `series_ids`
- `series_names`
- `published_at`
- `published_at_ts`
- `source_url`
- `topic`
- `types`
- `summary`
- `details`
- `canonical_terms`
- `surface_terms`

第一版使用 BM25 + 字段权重 + metadata filter，不使用向量、reranker、RRF 或 fallback chunk。

## Retrieve

Query parser 需要 LLM 配置：

```bash
export KB_LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export KB_LLM_API_KEY="..."
export KB_LLM_MODEL="qwen3.5-plus"
export KB_LLM_TEMPERATURE="0.0"
```

检索：

```bash
./kb retrieve "地平线上周周报讲了什么"
./kb retrieve "之亦最近关于大豆有什么新观点" --limit 8
```

`retrieve` 输出：

- 原始 query
- validated `CanonicalQuery`
- parser artifact
- ES request
- ES raw response
- 标准化 hits
- item-level grouped hits

`CanonicalQuery` 当前字段见 [`docs/elasticsearch_retrieval_v1.md`](/home/yux/github/personal_knowledge_base/docs/elasticsearch_retrieval_v1.md)。

## 删除

删除 normalized note：

```bash
./kb delete-note item_44f156d20fefb8ba
```

`delete-note` 会先按 `item_id` 删除 ES 中对应 topic card docs，再删除本地 normalized note。

删除整个 item：

```bash
./kb delete-item item_44f156d20fefb8ba
```

`delete-item` 会先按 `item_id` 删除 ES 中对应 topic card docs，再删除本地 item 记录和文件。

## ASR 配置

```bash
export KB_ASR_MODEL="turbo"
export KB_ASR_DEVICE="cuda"
export KB_ASR_COMPUTE_TYPE="float16"
export KB_ASR_BEAM_SIZE="5"
export KB_ASR_VAD_FILTER="1"
export KB_SPARSE_TIMESTAMP_SECONDS="30"
```

质量优先时可临时使用：

```bash
KB_ASR_MODEL=large-v3 ./kb add "<url>"
```

## 当前限制

- PDF 只抽文字，不识别图表
- 知识星球当前只内置一个 group 的抓取规则
- Series classifier 暂时不是 LLM 版本
- Elasticsearch 第一版只用 BM25，尚未接入向量和 reranker
- 最终总结回答尚未实现
- 未 normalized 成功的 item 不参与正式检索
- 缺少 `schema_version: 2` 的旧 normalized note 不再视为可用

## 推荐最小流程

```bash
./kb add "<source>"
./kb normalize "<source>"
./kb classify-series "<source>"
./kb index "<source>"
./kb retrieve "这个来源最近讲了什么"
```
