# Personal Knowledge Base

<img src="web/public/logo.png" alt="Personal Knowledge Base" width="128">

在本机收集研报、文章、会议录制和视频。可以按「投研资料」或「观点与经验」整理笔记，在 Library 中阅读，也可以检索资料并生成带引用的回答。

当前版本为 `0.1.9`。项目仍在开发中，旧命令可能发生变化。见 [更新记录](CHANGELOG.md)。

## 安装

**第一次使用请看[安装与首次导入](docs/installation.md)。** 文档包含 Windows / WSL、Linux 和 macOS 的准备步骤、无需密钥的试用方式，以及如何把资料放在其他磁盘上。

已安装 Python 3.10+、Node.js 22.12+、npm 和 FFmpeg 的用户，可在仓库根目录用 Bash 运行以下命令。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python scripts/check_environment.py --required-only
npm --prefix web ci
npm --prefix web run build
./serve
```

打开 [Library](http://127.0.0.1:8000/#library)。首次启动自动创建空库，Add 中没有预设。网页和 API 由同一进程提供，无需 Docker、Elasticsearch 或额外的网关。

默认的 Web 导入会调用模型。请先在 [Settings](http://127.0.0.1:8000/#settings) → Connections 配置自己的 API key，或参考 [环境变量示例](.env.example) 和 [配置说明](docs/configuration.md)。服务仅供本机单人使用，请保留默认的回环地址。

本项目仅授权个人非商业使用。可以分享仓库链接，重新发布或商用须另获许可。详见 [LICENSE](LICENSE)。第三方依赖保留各自的许可，例如 [PyMuPDF 的 AGPL 与商业授权](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。

## 处理流程

1. `add` 采集原始来源并抽取文本。
2. `normalize` 用云端模型生成模板化 Markdown，再由本地 parser 转成 `structured_note.json`。
3. `classify-series` 给 normalized note 回填稳定 `series` / `organizations` 元数据。
4. `index` 把 Normalize V3 `topic_cards` 写入本地 `data/search.sqlite`。
5. `retrieve` 调用远程 query parser，使用本地 BM25 和向量检索筛选候选，再交给 qwen3-rerank 排序。
6. `ask` 基于 `retrieve` 的证据包调用 LLM 生成带引用的回答。

## 支持来源

- `bilibili_video`
  - 单视频 URL
  - 作者空间页 URL
  - 作者空间的合集 URL（`https://space.bilibili.com/<mid>/lists/<season_id>?type=season`）；只导入该合集成员，不会回退为导入整个空间
  - 自动统一 `BV / av` 去重
  - BBDown 自动下载到 `data/tool_cache/bbdown/`
  - 新导入默认保存带音频的视频原件，便于 ASR 和画面信息抽取
  - 导入前会用当前 BBDown 登录 cookie 调用 Bilibili Web API 做低成本权限预检：免费视频和当前账号可播放的付费/充电/课程视频会继续下载；当前账号无权限的内容会标记为跳过，不进入下载和 ASR
  - 未登录导致试看片段时，会按源视频时长与实际媒体时长校验并报错

- `youtube_video`
  - 支持公开 YouTube 单视频 URL
  - 使用 `yt-dlp` 获取元数据、字幕和视频
  - 优先使用人工/自动字幕生成 transcript；没有可用字幕时下载视频并复用现有 ASR
  - 下载到视频后复用现有视频视觉抽帧、OCR 和视觉增强 normalize 流程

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
  - 使用 vendored downloader：[`vendors/xhs_replay_downloader`](vendors/xhs_replay_downloader)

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

- 本地视频
  - `mp4 / mkv / mov / m4v / webm / avi`
  - Web Console 的 Add 页面支持选择或拖入上传；上传时可填写标题、作者和组织
  - 原文件会复制到 item 的 `raw/` 目录，再复用 ffprobe、ASR、视觉抽帧和 OCR 流程
  - 本地视频按文件 sha256 去重

## 目录

- `data/meta.sqlite` 保存资料元数据、笔记、问答历史、Add 预设和设置
- `data/search.sqlite` 保存本地检索卡片、FTS5 索引和向量
- `data/items/<item_id>/raw/`: 原件与来源元数据
- `data/items/<item_id>/extracted/`: 转写、文本抽取和可选视频视觉 artifact
- `data/items/<item_id>/normalized/`: `model_note.md`、`structured_note.json` 和 `raw_model_output.json`
- `data/items/<item_id>/normalized/stage1_text/`: Normalize V3 第一阶段 chunk notes
- `data/tool_cache/`: BBDown、normalize batch 等工具缓存
- `exports/`: 手工导出的可读文本，非正式检索输入

检索使用 Normalize 后的卡片。RRF 合并 BM25 与向量候选，Rerank 不可用时沿用 RRF 顺序。

## CLI

在其他项目中可用 `kb-reader search "波动率"` 查本机笔记，用 `kb-reader source ITEM_ID` 核对原文。项目内也可以用 `./kb reader search "波动率"`。见[跨项目查询与 Agent skill](docs/agent_access.md)。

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
- `extract`
- `normalize`
- `classify-series`
- `migrate-search`
- `index`
- `index-delete`
- `retrieve`
- `reader`（`search`、`read`、`source`、`export-notes`）
- `ask`
- `web`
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

Bilibili 作者空间合集（仅导入该合集的视频）：

```bash
./kb add "https://space.bilibili.com/3461580035459135/lists/1861028?type=season"
```

重跑单视频或合集时会核对当前分 P。已转写的分 P 复用本地结果，失败和新增的分 P 会继续处理。同一视频的一处分 P 失败时，结果中会记录其来源和错误，其余分 P 继续导入。作者空间目前支持 `type=season` 合集，其他合集格式会返回错误。

Bilibili 登录：

```bash
./kb login-bilibili
```

Web Console 的 Settings → Connections 支持检测 Bilibili 登录状态，并通过二维码登录写入 BBDown cookie。Bilibili 空间页批量导入会复用该 cookie 做账号态权限预检，因此只会下载免费或当前账号有权限观看的付费/充电/课程视频；无权限视频和课程会被内部标记为跳过，后续重复同步同一空间页不会反复尝试下载。课程链接 `https://www.bilibili.com/cheese/play/ep...` 可以直接添加；空间页里识别到的课程条目会优先转换为对应的 cheese 链接再判断权限。

如果 BBDown 未登录或 cookie 过期，部分受限视频可能只能下载试看片段。导入流程会用源视频时长和实际媒体时长做校验，发现明显截断时直接报错，不会静默写入残缺内容。

YouTube 单视频：

```bash
./kb add "https://www.youtube.com/watch?v=ajhTv8seHuw"
```

当前只支持公开视频单条导入，不支持 playlist、会员内容和需要登录的私有视频。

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

如果未配置 token，或者 token 已过期，导入会直接报错。当前支持 `KB_ZSXQ_ACCESS_TOKEN` 环境变量，或 `.zsxq_credentials.json` 中的 `access_token`。
Web Console 的 Settings → Connections 可以检测知识星球 token 是否仍有效。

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

Web Console 的 Add 页面支持保存预设。适合 B站空间页、知识星球 group 这类稳定来源；保存后可以一键填入或执行，避免反复复制同一链接。

### Bilibili 更新

在 Add 保存作者空间链接（`https://space.bilibili.com/{mid}`）或具体合集链接（`https://space.bilibili.com/{mid}/lists/{id}?type=season`），然后在「Bilibili 更新」里点「订阅更新」。每条预设单独开关，默认关闭。订阅合集只检查该合集。

- 首次成功检查只记录现有视频。之后 KB 服务运行时每 6 小时检查一次，也可立即检查。检查只取清单，关闭浏览器后仍会运行。暂停后保留历史，删掉预设会一起清除其订阅记录。
- 新视频进入待选列表，默认全部不勾选。先在 Add 选择 Normalize 模式，再勾选并确认「导入所选」。忽略的条目不会在同一订阅中重复提示。直接点击原有的预设按钮仍会按整个来源执行。
- 作者空间每次只看最近 30 条投稿。两次检查之间新增超过 30 条时可能漏掉较早的投稿。合集检查最多 20 页，超出范围或遇到平台限制时会显示错误，保留上次成功记录。

## Extract

`extract` 用已有 `raw/` 原件重建 `extracted/`，不调用 normalize LLM。

适用场景：

- 重新生成 ASR 或文档抽取结果
- 为视频预生成 `extracted/visual/` 的场景帧和 OCR 缓存
- 为 PDF 预生成 `extracted/pdf_images/` 的图片候选缓存
- 在进入 V3 normalize 前批量刷新本地抽取产物

视频视觉抽取默认限制候选帧数量，避免移动画面导致成本失控：`180` 帧/小时、`6` 帧/分钟。超过限制时按时间确定性下采样。

命令：

```bash
./kb extract item_44f156d20fefb8ba
./kb extract "creator name"
./kb extract
./kb extract --no-visual
```

强制重建：

```bash
./kb extract --force
```

说明：

- `--force` 会重新生成抽取产物。普通抽取会在原件或缓存变化时更新。新抽取成功后才替换本地抽取产物并作废对应的 normalized note。本地检索库暂时无法写入时，旧卡片会从检索中排除，待清理任务保留在本地。
- `--no-visual` 只重建文本/ASR，不生成视频帧和 OCR artifact。
- 视频会重跑 ASR；有 `raw_video` 的视频会额外做本地抽帧和 OCR。
- Bilibili 新导入默认保存 `raw_video`；历史条目如果只有 `raw_audio`，可用 `python scripts/backfill_bilibili_raw_video.py` 补齐视频原件。该脚本不会删除音频或 transcript。
- PDF 图片候选按 `min(100, 页数 * 3)` 保留；超过上限时按固定种子抽样，避免 artifact 数量失控。
- `extract` 不做 qwen 选图/识图；这些仍由 `normalize --batch` 的 visual stages 处理。
- `extract` 按 item 串行执行。`ffmpeg` 抽帧和 OCR 内部已经会占用多核，并行多个 item 容易让 CPU、磁盘和 GPU 资源失控。

## Normalize

在 Web Console 的 **Add** 页用 **Normalize** 选择本批次的整理方式。选择对本批链接、合集中的各条视频或上传的文件生效。每个条目都会记住模式，后续可以直接点「继续」。已有成功的 V3 笔记会跳过。

| 整理方式 | 文本处理 | 成稿重点 |
| --- | --- | --- |
| 投研资料（默认） | 不超过 40,000 字符，一次读全文 | 按投研问题写卡片，保留判断、数据、时点、条件、风险和来源 |
| 投研资料（超过 40,000 字符） | 先提取中间笔记，再合并成稿 | 使用相同的投研规则。失败后可复用已校验的分段 |
| 观点与经验 | 任意长度均一次读全文 | 精选讲者的亲历、判断依据、取舍、反例和适用范围，略过通用操作和次要话题 |

**投研资料**（`research`）按提取文本去掉首尾空白后的字符数判断，包含原文中的时间戳。环境变量 `KB_NORMALIZE_SINGLE_PASS_CHARS` 设置一次成稿的上限，默认 40,000。进入两阶段后，`KB_NORMALIZE_CHUNK_CHARS` 仍控制每个提取分段的大小，默认 48,000。因此 42,000 字符的研报先整篇提取一次，再合并一次。已完成的 V3 笔记和索引无需重建。

**观点与经验**（`insights`）适合访谈、分享、课程和文章。在 Add 手动切换，视频优先读取合并相邻时间戳的完整转写。Library 按导读和小节展示，B 站视频可从时间戳回到原片。即使超过投研阈值，KB 也会提交完整正文。如果模型因上下文过长拒绝请求，任务会标为失败，KB 不会截断正文或自动改成两阶段。

两种模式沿用相同的模型和推理档位设置。阶段数仅指文本整理，视频选帧、识图和索引另计。

命令行可用 `./kb normalize item_44f156d20fefb8ba --mode insights`。省略 `--mode` 时沿用条目保存的选择。API 的 `/api/add-jobs`、`/api/add-files` 和 `/api/normalize` 接受可选字段 `normalize_mode`。

Normalize V3 生成以下文件和数据库记录。

- `data/items/<item_id>/normalized/stage1_text/chunk_*.md`（使用分段提取时）
- `data/items/<item_id>/normalized/model_note.md`
- `data/items/<item_id>/normalized/structured_note.json`
- `data/items/<item_id>/normalized/raw_model_output.json`
- `normalized_notes` 数据库记录

Normalize V3 约束：

- 需要分段提取时，Stage1 text 将完整文本按 chunk 整理成中间 notes
- 视频 item 会在 `extracted/visual/` 生成可缓存视觉 artifact：场景帧 manifest、OCR、选帧结果、视觉识别 notes 和成本统计
- 成稿阶段读取原文或 chunk notes，结合可选视觉 notes 输出 Markdown
- 本地 parser 将 Markdown 转换为 `schema_version: 3` 的 `structured_note.json`
- `topic_cards` 是唯一的文档子项，后续搜索以 topic card 为核心
- `summary` 是索引、embedding、rerank 和 ask answer 的主内容
- `details` / `tables` 是阅读和 evidence drill-down 内容，不进入 embedding/rerank/answer prompt
- 旧版 `theses / predictions / risks / methods / knowledge_points / key_facts` 并列结构已移除
- 缺少 `schema_version: 3` 的旧 note 视为过期，下次 normalize 会重跑覆盖

设计细节见 [`docs/normalize_v3.md`](docs/normalize_v3.md)。

V3 核心结构：

```json
{
  "schema_version": 3,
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
      "tables": [],
      "canonical_terms": [],
      "surface_terms": [],
      "instruments": [],
      "entities": [],
      "time_horizon": "",
      "evidence_refs": [],
      "quality_flags": []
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
./kb normalize --collect-only
```

额度恢复后可重跑原来的 normalize 命令。Stage1 会复用提示词、模型、执行配置和文件摘要均匹配的成功分块，只补缺失或失效的部分。升级前缺少这些记录的中间分块会重新生成一次，已有的成功 V3 笔记仍可直接使用。

某个批次查询、下载或处理失败时，结果会标明批次和错误，清单保留供下次收集，其他条目继续执行。Web 与 CLI 同时处理同一条目时，第二个调用会返回 `normalize_in_progress`。

默认 backend 是 `openai_compatible`，`--batch` 使用远程 Batch File。也可以切到本地 Codex backend，让 stage1 text / stage2 merge 通过本机 Codex 子进程执行：

```bash
export KB_NORMALIZE_BACKEND="codex_subagent"
export KB_CODEX_BIN="codex"
export KB_CODEX_MODEL="gpt-6.2-sol"
export KB_CODEX_REASONING_EFFORT="high"
export KB_CODEX_WORKERS="8"
./kb normalize --batch
```

Batch 行为：

- 只在显式 `--batch` 时使用批处理语义
- `openai_compatible` backend 使用远程 Batch File
- `codex_subagent` backend 使用本地 Codex queue；第一版为保守串行执行，不创建远程 batch manifest
- 每次执行会先收集已完成 batch 的结果
- `--collect-only` 只收集已完成 batch 并回写结果，不提交新 batch；该模式不支持指定 target。Codex backend 没有远程 pending batch，当前返回空状态
- `stage1_text`、`visual_select`、`visual_recognize`、`stage2_merge` 使用独立 batch manifest，不混模型/阶段
- 视频视觉阶段也走 batch：已有 pending 就跳过，完成后回写 `extracted/visual/`
- 当原文或所需的 chunk notes 就绪，且 visual 完成或跳过后，才会提交成稿任务
- 未完成 batch 不轮询、不重复提交
- 已有 V3 成功 note 的 item 会跳过；V1/V2 note 会重跑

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
  "series": [{"id": "weekly_report", "name": "Weekly Report", "organization_name": "Research Team"}],
  "organizations": ["Research Team"]
}
```

当前 classifier 只包含启动阶段的临时硬编码逻辑。长期目标是替换成独立 LLM classifier：读取 item meta 和 normalized summary，再根据用户预设 series description 打 tag。单个 item 可以属于多个 series。

Web Console 的 `Series` 页面可以维护 series 定义：

- `query_description`: 给 query parser 判断用户问题是否指向该 series
- `classifier_description`: 给未来 series classifier 判断某个 item 是否属于该 series
- `organization_name`, `creators`, `source_types`: 作为元数据和候选约束

保存后的 series 定义写入本地 SQLite；代码内置定义只作为兜底。

新建使用 `POST /api/series`，ID 已存在时返回 409，页面会保留草稿。编辑使用 `PUT /api/series/{series_id}`，请求体中的 `series_id` 必须与原 ID 一致，目标不存在时返回 404。原先通过 POST 更新定义的客户端需要改用 PUT。

## 本地检索索引

索引和主库位于同一个 `data/` 目录。原始资料、笔记和问答记录沿用原位置。运行 `python scripts/check_environment.py --required-only` 可检查本地检索依赖。

### 从 Elasticsearch 迁移

保留旧 ES 服务并暂停导入，先备份 `data/meta.sqlite`，然后在首次执行本地索引之前运行一次 `./kb migrate-search`。它逐张校验卡片和向量空间，复用旧向量，不调用 Embedding。验证检索成功后即可停掉 KB 的 ES 容器。迁移命令不会覆盖已有的 `data/search.sqlite`。缺少可用的旧向量时，使用 `./kb index` 从现有笔记创建索引，会产生 Embedding 用量。

### 日常同步

索引按 item 在 SQLite 事务内更新。已索引且内容相同的卡片组会跳过。以下命令按需选择。

```bash
./kb index
./kb index --batch
./kb index --collect-only
./kb index "creator_name"
./kb index item_44f156d20fefb8ba
```

`index --batch` 使用 OpenAI-compatible Batch File API 提交 embedding 请求。它先收集与当前 embedding 配置和本地索引匹配的已完成批次，再为需要更新的 topic card 提交新请求。`index --collect-only` 只收集兼容批次。`--recreate` 只能用于全量索引，配合 `--batch` 时会为重建的索引提交新请求。

更换 Embedding 服务地址、模型或维度后，已有索引仍可用 BM25 和 Rerank。确认需要全量重新生成向量时运行 `./kb index --recreate`。这个操作会清空当前检索索引并消耗 Embedding 用量。详见[迁移与恢复说明](docs/retrieval.md#operations)。

删除本地检索卡片可使用下列命令。

```bash
./kb index-delete item_44f156d20fefb8ba
./kb index-delete --all
```

成功删除索引文档后，删除前提交的 embedding batch 不会将这些文档写回新索引。需要再次索引时可以重新运行 `index`。

本地检索只索引 Normalize V2/V3 `topic_cards`，不包含 transcript 或 source_text fallback。新 normalize 只产 V3，V2 仅作为迁移期可读可索引格式。

每个 topic card 在本地保留以下主要字段。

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
- `tables_text`
- `canonical_terms`
- `surface_terms`

Jieba 对卡片和查询做相同的中文分词。SQLite FTS5 用 BM25 找关键词，NumPy 计算精确余弦相似度，RRF 合并去重后交给 qwen3-rerank。所有候选都先应用 parser 生成的 metadata/time filter，不使用 transcript/source_text fallback chunk。

V3 检索语义：

- embedding 文本只包含标题、作者/时间/series、topic、summary、terms、instruments/entities。
- BM25 仍索引 `details` / `tables_text`，但权重很低，只用于补召回，不让阅读细节主导排序。
- rerank 和 ask answer prompt 默认只使用 `summary`、metadata 和 terms；用户需要细节时通过 evidence 跳转到 topic card 内展开 `details` / `tables`。

## Retrieve

Query parser 和 answer synthesis 需要 LLM 配置：

```bash
export KB_LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export KB_LLM_API_KEY="..."
export KB_LLM_MODEL="qwen3.8-flash"
export KB_LLM_TEMPERATURE="0.0"
export KB_LLM_TIMEOUT_SECONDS="600"
```

Embedding / rerank 配置：

```bash
export KB_EMBEDDING_MODEL="text-embedding-v4"
export KB_EMBEDDING_DIMENSION="1024"
export KB_EMBEDDING_BATCH_SIZE="10"
export KB_RERANK_MODEL="qwen3-rerank"
export KB_RERANK_TOP_N="30"
export KB_RETRIEVAL_BM25_CANDIDATES="30"
export KB_RETRIEVAL_VECTOR_CANDIDATES="30"
export KB_RETRIEVAL_RERANK_CANDIDATES="30"
```

默认情况下 embedding 和 rerank 复用 `KB_LLM_API_KEY`。只有需要拆分 endpoint、模型或 key 时，才设置：

```bash
export KB_EMBEDDING_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export KB_EMBEDDING_API_KEY="..."
export KB_RERANK_URL="https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
export KB_RERANK_API_KEY="..."
export KB_RERANK_INSTRUCT="Given a user query for a personal investment knowledge base, rank the candidate notes by whether they directly answer the query."
```

`KB_RETRIEVAL_RERANK_CANDIDATES` 控制送入 rerank 的候选数量，`KB_RERANK_TOP_N` 控制 rerank API 返回数量。两者默认均为 `30`。
`text-embedding-v4` 当前实测 batch size 不能超过 `10`，因此默认 `KB_EMBEDDING_BATCH_SIZE=10`。

检索：

```bash
./kb retrieve "上周周报讲了什么"
./kb retrieve "最近关于大豆有什么新观点" --limit 8
```

`retrieve` 输出：

- 原始 query
- validated `CanonicalQuery`
- parser artifact
- 本地 BM25 和向量候选、向量状态与 Embedding 用量
- RRF merged candidates
- rerank request / raw response
- 标准化 hits
- item-level grouped hits
- `answerability`，用于标记 `ok` 或 `no_results`

`CanonicalQuery` 当前字段见 [本地检索说明](docs/retrieval.md)。

仅指定年月日的时间范围按上海时间覆盖首尾两天的全天。例如开始和结束都是同一天时，检索会包含当天 00:00:00 到 23:59:59 的内容。昨天、上周等日历范围也使用上海时间。带时区的时间戳保留原来的时间含义。

当前 query parser 会把主题拆成：

- `primary_topics`: 用户真正询问的核心对象
- `secondary_topics`: 上位概念或相关扩展
- `intent_terms`: 观点、计划、风险、总结等问法意图词

检索时 `primary_topics` 权重最高，`secondary_topics` 和 `intent_terms` 用于补充评分。BM25 和向量候选使用相同的筛选条件。`recent/latest` 会先限制最近 45 天，BM25 再用 15 天半衰期加权。`yesterday/last_week/this_week/this_month` 按上海时间转换为日历范围。未指定时间范围时，BM25 采用 90 天半衰期，不限制发布日期。

## Ask

`ask` 是当前正式回答入口。它不会读取 transcript/source_text 原文，也不会调用旧搜索 fallback；它只消费 `retrieve` 返回的 `grouped_hits`，将 top evidence pack 发给回答模型。

```bash
./kb ask "最近关于大豆有什么新观点" --limit 5
./kb ask "最近周报讲了什么"
```

使用 `codex_subagent` 回答时，问答和 Normalize 共用设置页 Models 下的 `Codex Model` 和推理强度。使用 `openai_compatible` 回答时，问答默认跟随 `KB_LLM_MODEL`，可通过 `KB_ANSWER_MODEL` 单独指定。

```bash
export KB_ANSWER_MODEL="qwen3.8-flash"
export KB_ANSWER_TEMPERATURE="0.2"
export KB_ANSWER_MAX_ITEMS="6"
export KB_ANSWER_MAX_CARDS_PER_ITEM="3"
export KB_ANSWER_TIMEOUT_SECONDS="180"
```

`ask` 输出：

- `answer_markdown`: 带 `[E1]` 形式引用的回答
- `citations`: 引用编号对应的 item/card/source metadata
- `retrieval`: 完整 retrieve artifact，便于检查召回和 rerank
- `answerability`: 检索层对证据可回答性的判断

回答层 prompt 的约束：

- 只允许使用 evidence pack，不补充外部知识
- 每个实质性判断必须引用证据编号
- 检索置信度不足时必须说明不足
- 区分直接证据和弱相关背景证据
- 对“最近/周报/几场分别说了什么”按时间和来源组织
- 对主题观点类问题综合共同点、变化和分歧

## Web Console

完成[安装](#安装)后，运行 `./serve` 或 `./kb web --host 127.0.0.1 --port 8000`。KB 同时提供 `web/dist/` 中的网页和 `/api/` 接口。下方链接使用默认端口。

Web Ask 保存答案正文、最终引用（含当时的摘要和来源）、查询条件、可回答性及用量。Stages 中的候选只保存标题、分数和排序。已有历史会在首次打开数据库时按同一格式精简。需要检查完整检索过程时可以使用 `./kb retrieve`。

### 开发和浏览器测试

修改前端后运行 `npm --prefix web run build` 并刷新页面。开发时也可以运行 `npm --prefix web run dev` 启用热更新，[Vite 开发页面](http://127.0.0.1:5173) 会把 `/api` 请求转发到已经运行的 KB 后端。

仅运行网页无需安装 Playwright 浏览器。要执行浏览器回归测试，在仓库根目录运行以下命令。测试拦截 API 并使用固定数据。

```bash
npm --prefix web run browser:install
npm --prefix web run browser:check
npm --prefix web test
```

### 已配置 Localweb 的 WSL 环境（可选）

如果已有将 `kb.localhost:8787` 转发到 `127.0.0.1:8000` 的 Localweb 登记，并由 `personal-kb.service` 运行 KB，可以直接打开[网关入口](http://kb.localhost:8787/#library)。无需重复启动 `./serve`。

```bash
localwebctl status kb
localwebctl check kb --wait 10
localwebctl logs kb
```

修改 Python 后端后可用 `localwebctl restart kb` 重启服务。若系统提示需要管理员授权，使用 `sudo systemctl restart personal-kb.service`。

### 页面与常用操作

- [Ask](http://127.0.0.1:8000/#ask) 展示回答与历史记录。Evidence 按来源分组保留引用时的摘要，点击卡片可打开对应笔记。展开 Diagnostics 可查看 Retrieval 各阶段的候选标题和得分，以及 Schema 中的查询条件和可回答性。
- [Library](http://127.0.0.1:8000/#library) 用于浏览和管理资料，每页 50 条。可按标题、作者、摘要、来源类型或 item ID 筛选。按来源或作者缩小范围后，状态计数会随之更新。选择「待处理」或「失败」可查看需要处理的记录。点「继续」会按当前结果补齐缺少的步骤。已有文本时从 Normalize 继续，笔记已成功时只补索引。
- [Search](http://127.0.0.1:8000/#search) 默认搜笔记正文、卡片和表格。可切到「原文」查文档或视频转写，也可以同时查两者。多个关键词用空格分隔，按 Enter 搜索，同一篇笔记或原文需包含全部关键词。点击结果标题定位上下文，有页码或时间戳时会随结果显示。返回搜索结果会保留筛选条件和页码。
- 全文搜索在服务进程中按需缓存，首次搜索原文时需要读盘，先限定作者或来源可以缩小范围。普通 Library 浏览不会预读原文。该功能不依赖模型或 Ask 的混合检索索引。
- [Add](http://127.0.0.1:8000/#add) 支持链接、本地路径、文件上传和腾讯会议的 `Copy as cURL (bash)`。Pipeline Status 优先展示活动任务。获取合集的条目清单后显示逐项进度。对已保存的失败项，可点 Resume item 单独重试，沿用原任务的阶段开关。排到时会复核进度，跳过已经完成的工作。B 站、YouTube 和小红书回放缺少原件时会在 Extract 前尝试补下载该条资料。未成功保存的来源可能需要重新添加。
- [Series](http://127.0.0.1:8000/#series) 管理 series 定义并支持全量重扫。
- [Settings](http://127.0.0.1:8000/#settings) 在 Models 中设置共用模型，在 Tasks 中确认 Query parsing、Answer、Normalize 和 Video 的实际选择。Connections 管理 API 和来源登录，Advanced 包含独立的 API 回答模型、Embedding、检索和运行参数。修改与 Reset 一起点 Save changes 保存。服务会先校验整组改动，校验失败时保留草稿和原配置。
- Normalized Note 展示 doc summary、terms 和 topic cards。V3 卡片内可展开 details 和 tables，原始 JSON 默认折叠。

`GET /api/items` 不带参数时保留原有全量响应。分页客户端使用 `/api/items?page=1&page_size=50`，可附加 `q`、`source`、`creator` 和 `health`（`all`、`ok`、`warn` 或 `error`）。`counts` 在状态筛选前统计，`total` 是筛选后的条目数。列表使用 SQLite 摘要缓存，数据库发生写入后重新读取。

小红书回放和腾讯会议录制的 URL 通常不是稳定知识来源链接，Web UI 默认不展示这两类 item 的 `Open source` 链接。

Web Console 供本地单用户使用。Add 页可取消排队或运行中的任务。取消后允许当前操作收尾，B 站合集和多分 P 视频会在下一条或下一分 P 前停止，已导入内容会保留。任务历史保存在服务进程内存中，刷新页面不会丢失，重启服务会清空历史。重启后可在 Library 逐条继续。详见[资料状态、任务进度与中断恢复](docs/task_lifecycle.md)。

## 删除

`delete-item`、`delete-note` 和 `index-delete` 默认只处理一个目标。建议使用资料 ID。作者、目录或链接匹配多条资料时，命令会停止并报告数量，确认批量操作后可在原命令加 `--multiple`。B 站链接指定 `?p=2` 时只处理第二分 P。全库操作须单独传入 `--all`，不能同时指定目标或 `--multiple`。Web 的单项删除接口仅接受已入库的资料 ID。

删除 normalized note：

```bash
./kb delete-note item_44f156d20fefb8ba
```

`delete-note` 会移除本地 normalized note，并清理对应的 检索卡片。

删除整个 item：

```bash
./kb delete-item item_44f156d20fefb8ba
```

`delete-item` 会移除本地 item 记录和文件，并清理对应的检索卡片。文件删除失败时保留资料记录供重试，已经移除的文件无法自动恢复。批量结果中 `item_ids` 列出已删除的资料，`errors` 列出失败项。有失败时命令返回非零退出码。

本地检索库暂时无法写入时，本地删除照常完成，旧卡片会从检索中排除。恢复后可以运行 `./kb index-delete <item_id>` 重试清理，即使该条目已经删除。常规索引也会重试待清理任务。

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

- PDF 已抽取图片候选，但暂未把 PDF 图片送入视觉 LLM 和 normalize
- 知识星球当前只内置一个 group 的抓取规则
- Series classifier 暂时不是 LLM 版本
- Jieba 尚未接入专用的领域词典或同义词表
- `ask` 只总结 normalized topic card summaries，不读取原文全文；如果 V3 summary 过窄，回答层不会自动读取 details/tables
- 未 normalized 成功的 item 不参与正式检索
- 缺少 `schema_version: 3` 的旧 normalized note 会在新 normalize 时重跑；V2 仅在迁移期允许索引

## 推荐最小流程

```bash
./kb add "<source>"
./kb extract "<source>"
./kb normalize "<source>"
./kb classify-series "<source>"
./kb index "<source>"
./kb ask "这个来源最近讲了什么"
```
