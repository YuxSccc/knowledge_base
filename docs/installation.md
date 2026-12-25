# 安装与首次导入

按下面的步骤可以在自己的电脑上运行 KB。网页、API 和 SQLite 都在本机运行。浏览资料和导入本地文本可以先不配置模型。默认的网页导入会继续执行 Normalize 和索引，这两步会向模型服务发送资料并可能产生费用。

## 1. 准备环境

以下命令使用 Bash。Windows 用户请在 WSL 的 Linux 终端中完成安装和启动，浏览器可以在 Windows 中打开。

- **Ubuntu / WSL** 可用 `sudo apt update` 和 `sudo apt install git python3 python3-venv python3-pip ffmpeg` 准备基础工具。另行安装带 npm 的 [Node.js](https://nodejs.org/en/download)。
- **macOS** 如果已安装 Homebrew，可用 `brew install git python node ffmpeg` 准备工具。
- **其他 Linux 发行版** 使用对应的包管理器安装 Git、Python、venv、FFmpeg 和 Node.js。FFmpeg 需要包含 `ffprobe`。

用 `python3 --version`、`node --version` 和 `npm --version` 检查当前终端。Python 至少需要 3.10。前端使用 Vite 7，推荐 Node.js 22.12 或更高版本，也支持 20.19 及以上的 20.x。只用命令行处理本地文档可以跳过 Node.js 和前端构建。

## 2. 安装项目

已获取源码的用户直接在仓库根目录从 `python3 -m venv .venv` 开始。若 GitHub 提示需要登录，请先确认当前账号有仓库访问权限。

```bash
git clone https://github.com/YuxSccc/knowledge_base.git
cd knowledge_base
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python scripts/check_environment.py --required-only
npm --prefix web ci
npm --prefix web run build
```

检查结果应全部为 `OK`。本地检索需要 Python 的 SQLite 支持 FTS5 和 JSON，安装时会自动装好 Jieba 和 NumPy。前端构建产物在 `web/dist/`。日常运行无需单独启动前端、Docker 或 Elasticsearch。

### 在首次启动前指定其他磁盘（可选）

默认情况下，第一次运行 `./serve` 或导入资料时，KB 会在仓库根目录创建 `data/`。使用默认位置可以直接跳到第 3 步。

目前没有数据目录设置项。想把资料放在其他磁盘上，可以在新安装时将仓库根目录的 `data` 建为目录符号链接。先确认目标磁盘已挂载，并把下面的示例路径换成自己有写入权限的绝对路径。

```bash
target="/path/to/your/disk/knowledge_base/data"
if [ ! -e data ] && [ ! -L data ]; then
    mkdir -p "$target" && ln -s "$target" data
fi
ls -ld data
```

已有资料时请先停止服务、备份整个 `data/`，再进行迁移。外置盘需要在每次启动前挂载。更换链接会切换整套知识库，包括预设、设置和登录信息。

## 3. 启动和验证

在仓库根目录运行 `./serve`，保持终端打开，访问 [Library](http://127.0.0.1:8000/#library)。首次打开时资料数为零，[Add](http://127.0.0.1:8000/#add) 显示「暂无预设」。新库还没有检索索引，启动时可能看到本地索引不可用的提示。首次成功执行 Index 后会创建索引。

想先验证本地导入，在仓库目录另开一个终端运行以下命令。

```bash
source .venv/bin/activate
./kb add docs/installation.md
```

命令返回 `extracted` 后刷新 Library，应能看到这篇安装说明。这一步只抽取文本。配置好模型后，可在 Library 点「继续」完成后续处理。

按 `Ctrl+C` 停止服务。下次启动只需进入仓库，运行 `source .venv/bin/activate` 和 `./serve`。如果 8000 端口已被占用，可用 `KB_WEB_PORT=8001 ./serve`，然后访问 [8001 端口](http://127.0.0.1:8001/#library)。

## 4. 配置模型

### 使用网页

打开 [Settings](http://127.0.0.1:8000/#settings) → Connections，填写自己的百炼 API key，点 **Save changes**。默认配置使用同一个 Key 调用文本模型、Embedding 和 Rerank。请确认账号已开通相应模型。可以在 Models 切换文本模型，在 Tasks 查看各步骤实际使用的模型。

### 使用环境变量

也可以把 [配置示例](../.env.example) 复制为本机的 `.env`。只需启用自己需要的选项。已有此文件时直接编辑即可。

```bash
cp -n .env.example .env
chmod 600 .env
```

用编辑器去掉所需行开头的 `# ` 并填写值，例如 `KB_LLM_API_KEY`。KB 不会自动读取 `.env`。在启动服务的终端里先加载自己编辑过的文件。

```bash
source .venv/bin/activate
source ./.env
./serve
```

网页中保存的设置优先于环境变量。要恢复环境变量，先对对应设置点 Reset 并保存。使用 Codex 整理文本或生成回答时，仍需为查询解析、Embedding 等步骤准备相应的 API。详见[完整配置](configuration.md)。

## 5. 添加自己的资料

- **文档与链接** 在 Add 中选择「投研资料」或「观点与经验」，上传文件或粘贴链接。任务完成后在 Library 阅读笔记，在 Ask 提问。
- **视频转写** 默认使用 CUDA 和 `float16`。没有可用 CUDA 环境时，在 Settings → Advanced 中把 ASR Device 设为 `cpu`，ASR Compute Type 设为 `int8`。首次转写可能需要下载模型。画面 OCR 还需要 Tesseract 和相应语言包。
- **平台登录** B 站可在 Settings → Connections 扫码登录。小红书直播回放需要另行运行 `bash scripts/setup_xhs_downloader.sh`。知识星球当前仅支持[已配置采集规则的群组](../README.md#支持来源)，需自行提供有效凭据。

## 数据和隐私

原件、转写和笔记保存在 `data/items/`。Add 预设、问答历史和网页设置保存在 `data/meta.sqlite`，检索索引在 `data/search.sqlite`，下载工具和部分登录文件在 `data/tool_cache/`。克隆代码不会复制这些数据。不同浏览器连接同一个 KB 实例时会看到同一套资料和预设。

Web Console 用于本机单人操作，没有用户登录隔离，请勿直接暴露到公网。不要分享 `data/`、`.env` 或未脱敏的任务详情。腾讯会议的 cURL 和任务记录可能包含 Cookie 和临时下载令牌。

## 常见问题

| 现象 | 处理方式 |
| --- | --- |
| 打开首页返回 404 | 在仓库根目录完成前端构建，再重启 `./serve`。 |
| 报错缺少 `python-multipart` | 确认已激活项目虚拟环境，重新运行 `python -m pip install -e .` 和环境检查。 |
| 网页可以打开，但 Normalize 报错缺少 Key | 检查 Connections 中的配置，或在加载了 `.env` 的终端重新启动服务。 |
| Windows 下找不到 `./serve` 或 `ffmpeg` | 确认在 WSL 中进入仓库目录，并且依赖也安装在该 WSL 发行版中。 |
