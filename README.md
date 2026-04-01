# Personal Knowledge Base

个人知识库工具，当前重点支持：
- Bilibili 视频与作者空间页
- 知识星球 group 链接
- 小红书直播回放链接
- 腾讯会议录制 `curl`
- 本地 `pdf / md / txt`
- 本地目录递归导入

当前主链路已经可以跑通：
- `add` 原始数据入库
- `extracted` 文本抽取 / 转写
- `normalize` 生成 `structured_note.json`
- `index` 建本地检索索引
- `search / ask` 做结构化检索

## 当前支持

### 来源类型

- `bilibili_video`
  - 支持单视频 URL
  - 支持作者空间页 URL
  - 自动统一 `BV / av`，同一视频不会重复建 item
  - 首次使用可自动下载官方 BBDown release
  - 完整下载通常需要登录 Bilibili
  - 下载后会校验“源视频时长 vs 实际音频时长”，试看内容会直接报错

- `zsxq_talk`
- `zsxq_pdf_document`
  - 支持知识星球 group 链接
  - 当前内置规则只覆盖 `https://wx.zsxq.com/group/51112284418814`
  - 会抓取：
    - 文件名包含 `Weekly Wrap` 的 PDF
    - 加权长度 `>= 1200` 的长文 talk
      - 中文按 `1`
      - 英文和数字按 `0.5`
      - 符号不计
  - 认证支持：
    - `KB_ZSXQ_ACCESS_TOKEN` / `KB_ZSXQ_USER_AGENT`
    - 或仓库根目录 `.zsxq_credentials.json`
  - 同步策略：
    - 首次执行 `kb add <group_url>` 默认回看最近 180 天
    - 后续再次执行同一个 `kb add <group_url>` 时，按最近同步时间增量回看，并保留 7 天 overlap

- `xiaohongshu_live_replay`
  - 支持小红书直播回放分享链接
  - 使用仓库内 vendored downloader：[`vendors/xhs_replay_downloader`](/home/yux/github/personal_knowledge_base/vendors/xhs_replay_downloader)

- `tencent_meeting_recording`
  - 支持浏览器控制台复制的 `curl ...`
  - 当前建议直接使用 `Copy as cURL (bash)`
  - 自动解析：
    - 录制时间
    - 录制片段序号
    - 视角变体（如 `speaker`）
  - 下载时会使用 `curl` 里携带的 Cookie / Header
  - 标题标记 / 组织 / 作者通过交互方式补充，可留空

- 本地文档
  - `pdf`
  - `md / markdown`
  - `txt`
  - 支持传入单文件
  - 支持传入目录并递归扫描
  - 本地文档按文件 `sha256` 去重，不看文件名

### 已实现能力

- 原始文件落盘
- 音频转写
- PDF 文本抽取
- 稀疏时间戳 Markdown 导出
- 结构化 normalize
- 本地 dense + lexical 检索
- 自然语言 `ask`
- 批量 `batch-add`
- item 级删除 / 索引删除 / note 删除

### 当前不做

- YouTube 导入
- PDF 图像理解 / 图表识别
- 自动 agent 总结回答
- 多模态检索
- 本地生成式问答模型作为主检索入口
- 通用知识星球规则自动发现

## 安装要求

- Python `>= 3.10`
- `ffmpeg`
- `ffprobe`
- 如果要本地 ASR，建议有可用 GPU

安装 Python 依赖：

```bash
pip install -e .
```

实验脚本依赖单独安装：

```bash
pip install -r requirements-experiments.txt
```

## 目录结构

- [`data/meta.sqlite`](/home/yux/github/personal_knowledge_base/data/meta.sqlite)
  - SQLite 主数据库
- [`data/items/<item_id>/raw/`](/home/yux/github/personal_knowledge_base/data/items)
  - 原件与来源元数据
- [`data/items/<item_id>/extracted/`](/home/yux/github/personal_knowledge_base/data/items)
  - 转写 / 文本抽取结果
- [`data/items/<item_id>/normalized/`](/home/yux/github/personal_knowledge_base/data/items)
  - `structured_note.json`
- [`data/tool_cache/`](/home/yux/github/personal_knowledge_base/data/tool_cache)
  - BBDown、batch 文件、实验缓存等
- [`exports/`](/home/yux/github/personal_knowledge_base/exports)
  - 人类可读导出

## CLI

查看所有命令：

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
- `index`
- `delete-note`
- `delete-index`
- `delete-item`
- `search`
- `ask`

## 导入

### 1. 导入 Bilibili 视频

```bash
./kb add "https://www.bilibili.com/video/BV1DpATzhEni"
```

### 2. 导入 Bilibili 作者全部视频

```bash
./kb add "https://space.bilibili.com/1039025435"
```

或者只列出链接：

```bash
./kb list-up "https://space.bilibili.com/1039025435" --output exports/up_videos.txt
```

### 3. Bilibili 登录

首次完整下载 B 站音频前，通常先登录：

```bash
./kb login-bilibili
```

说明：
- BBDown 会自动下载到 [`data/tool_cache/bbdown/`](/home/yux/github/personal_knowledge_base/data/tool_cache/bbdown)
- 登录态文件默认在仓库根目录生成 `BBDown.data`

### 4. 导入小红书直播回放

```bash
./kb add "<小红书直播回放分享链接>"
```

### 5. 导入知识星球 group

准备认证，任选其一。

方式一，环境变量：

```bash
export KB_ZSXQ_ACCESS_TOKEN="你的 zsxq_access_token"
export KB_ZSXQ_USER_AGENT="浏览器里的 User-Agent"
```

方式二，仓库根目录 `.zsxq_credentials.json`：

```json
{
  "access_token": "你的 zsxq_access_token",
  "user_agent": "你的 User-Agent"
}
```

导入：

```bash
./kb add "https://wx.zsxq.com/group/51112284418814"
```

### 6. 导入本地 PDF / Markdown / Text

```bash
./kb add "26-03-15 《WEEKLY WRAP》.pdf"
./kb add "notes.md"
./kb add "docs/"
```

说明：
- 目录会递归扫描支持的文件类型
- PDF 当前只做文本抽取，不做图表识别

### 7. 导入腾讯会议录制

直接传入整段 `curl ...`：

```bash
./kb add "curl 'https://...mp4?...' -H '...' -b '...'"
```

或者不传参数进入交互粘贴模式：

```bash
./kb add
```

然后把整段 `curl ...` 粘贴进去，再输入一个空行结束。

导入过程中会交互询问这三项，可直接回车留空：
- 标题标记
- 组织
- 作者/主讲人

### 8. 批量导入

```bash
./kb batch-add sources.txt
```

`sources.txt` 支持：
- URL
- 本地相对路径
- 本地绝对路径
- 空行
- `#` 注释行

行为：
- 同一批文件内重复行会跳过
- 已入库内容会直接短路，不会重复下载/转写

## 导出

### 导出单个或多个 item

```bash
./kb export "战国时代_姜汁汽水" --format plain
./kb export "战国时代_姜汁汽水" --format markdown
./kb export "https://space.bilibili.com/1039025435" --format plain
```

支持格式：
- `plain`
- `markdown`
- `markdown-full`
- `json`
- `all`

文件名会尽量使用人类可读格式，如：
- `{作者}_{标题}.txt`
- `{作者}_{标题}.md`

## Extracted 层

### Bilibili / 小红书回放

默认会生成：
- `transcript.json`
- `transcript.md`
- `transcript_sparse.md`
- `transcript.txt`

当前默认稀疏时间戳间隔是 `30s`。

### 本地文档

默认会生成：
- `source_text.json`
- `source_text.md`
- `source_text.txt`

## Normalize

### 作用

把 `extracted` 层内容送去云端模型，生成结构化的：
- `structured_note.json`
- `raw_model_output.json`

Normalize 默认读取仓库根目录的 [`prompt`](/home/yux/github/personal_knowledge_base/prompt)。

### 同步 normalize

```bash
./kb normalize "https://www.bilibili.com/video/BV1DpATzhEni"
```

行为：
- 如果 target 还没 `add`，会先自动 `add`
- 默认走同步 `chat/completions`
- 已经有成功结果会跳过

### Batch normalize

```bash
./kb normalize --batch "https://www.bilibili.com/video/BV1DpATzhEni"
./kb normalize --batch
```

行为：
- 只在显式加 `--batch` 时使用 batch file
- 会先检查历史 batch
- 已完成的 batch 会写回 `structured_note.json`
- 未完成的 batch 不轮询、不重复提交

## Index

建立本地检索索引：

```bash
./kb index
./kb index "https://www.bilibili.com/video/BV1DpATzhEni"
```

当前索引策略：
- Dense：Qdrant local
- Lexical：SQLite FTS5

检索单元当前主要来自：
- `structured_note.json` 的拆分单元
- 没有 normalize 时，会回退到 transcript/document chunk

## Search / Ask

### 结构化搜索

```bash
./kb search --creator "战国时代_姜汁汽水" --keyword 石油 --kind viewpoint --limit 10
./kb search --source-type pdf_document --keyword 原油 --limit 5
./kb search --from 2026-03-01 --to 2026-03-31 --keyword 私募信贷
```

支持参数：
- `--creator`
- `--from`
- `--to`
- `--source-type`
- `--kind`
- `--keyword`
- `--limit`

当前 `kind`：
- `viewpoint`
- `theory`
- `prediction`
- `action`
- `watch`
- `risk`
- `fact`
- `overview`

### 自然语言查询

```bash
./kb ask "战国时代最近一个月对石油的主要看法是什么"
./kb ask "最近有哪些和私募信贷相关的内容"
```

当前 `ask` 会：
- 解析作者
- 解析时间范围
- 提取 kind / keywords
- 收敛成和 `search` 同一条检索路径

当前不做：
- 云端总结回答
- 本地 LLM query parser 作为默认解析器

## 删除与重建

### 删除 normalized

```bash
./kb delete-note "https://www.bilibili.com/video/BV1DpATzhEni"
```

删除：
- `normalized/structured_note.json`
- `normalized/raw_model_output.json`
- `normalized_notes` 记录
- note 派生索引

### 删除索引

```bash
./kb delete-index "https://www.bilibili.com/video/BV1DpATzhEni"
```

### 删除整个 item

```bash
./kb delete-item "https://www.bilibili.com/video/BV1DpATzhEni"
```

删除：
- item 目录下的 `raw / extracted / normalized`
- SQLite item 记录
- note
- 检索索引

如果导入错了试看片段、登录态失效、原件需要彻底重下，应该用 `delete-item`，不要只手工删文件。

## 环境变量

### LLM

```bash
export KB_LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export KB_LLM_API_KEY="..."
export KB_LLM_MODEL="qwen3.5-plus"
export KB_LLM_TEMPERATURE="0.0"
```

可选：

```bash
export KB_LLM_TIMEOUT_SECONDS="300"
export KB_LLM_BATCH_COMPLETION_WINDOW="24h"
export KB_LLM_DEBUG_PROMPT=""
```

说明：
- `KB_LLM_BASE_URL` 要用 DashScope OpenAI-compatible 地址
- 不要填 `apiHost`
- 如果你之前导出过 `KB_LLM_DEBUG_PROMPT`，记得：

```bash
unset KB_LLM_DEBUG_PROMPT
```

### ASR

```bash
export KB_ASR_MODEL="turbo"
export KB_ASR_DEVICE="cuda"
export KB_ASR_COMPUTE_TYPE="float16"
export KB_ASR_BEAM_SIZE="5"
export KB_ASR_VAD_FILTER="1"
export KB_SPARSE_TIMESTAMP_SECONDS="30"
```

默认：
- ASR model: `turbo`
- 稀疏时间戳：`30s`

如果要质量优先：

```bash
KB_ASR_MODEL=large-v3 ./kb add "<url>"
```

## API 调试脚本

仓库根目录提供了一个独立探针脚本：
- [probe_normalize_api.py](/home/yux/github/personal_knowledge_base/probe_normalize_api.py)

用途：
- 单独测试 API 端的 normalize 输出稳定性
- 手动切换 `temperature`
- 手动切换 `enable_thinking`
- 手动设置 `SYSTEM_PROMPT`
- 把请求与响应完整落盘到根目录时间戳文件

运行：

```bash
unset KB_LLM_DEBUG_PROMPT
python probe_normalize_api.py
```

## 实验脚本

[`experiments/`](/home/yux/github/personal_knowledge_base/experiments) 下保留了一批能力感知脚本，用于测试：
- dateparser
- RapidFuzz 作者匹配
- GLiNER
- 本地 embedding
- Qdrant local
- SQLite FTS5
- hybrid 检索
- 本地小模型 query rewrite

这些脚本不属于正式 CLI，但可用于评估技术路线。

## 当前已知限制

- PDF 只抽文字，不识别图表
- 网页端模型输出和 API 输出可能存在明显差异
- DashScope 的 `usage` 统计不适合拿来直接推断 prompt 是否完整
- Bilibili 未登录时，部分视频只能下载试看片段；当前会在下载后按时长校验并直接报错
- Batch normalize 是离线模型接口，完成时间不保证
- 知识星球当前只内置了一个 group 的抓取规则

## 推荐最小流程

```bash
./kb add "https://www.bilibili.com/video/BV1DpATzhEni"
./kb normalize "https://www.bilibili.com/video/BV1DpATzhEni"
./kb index "https://www.bilibili.com/video/BV1DpATzhEni"
./kb ask "这期视频对石油的主要看法是什么"
```
