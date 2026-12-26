# 在其他项目中查询 KB

只需要启动一个 KB Web 服务。其他项目中的 Agent 可以用 `kb-reader` 获取 JSON，在当前对话中组织答案。搜索和阅读不会创建 Ask 记录，也不会调用 Embedding、Rerank 或生成模型。交给外部 Agent 的文本会进入该对话的上下文。

## 一次性安装

按照[安装指南](installation.md)安装后，`kb-reader` 与 `kb` 位于同一 Python 环境。`kb reader search` 与 `kb-reader search` 等价。更新旧环境时重新运行 `python -m pip install -e .`。若其他项目不会激活该环境，可以单独安装只依赖 Python 3.10+ 标准库的客户端。下面的命令在仓库根目录执行，假定本机还没有同名命令和 skill。

```bash
mkdir -p "$HOME/.local/bin" "$HOME/.agents/skills"
install -m 755 src/personal_kb/reader.py "$HOME/.local/bin/kb-reader"
cp -R skills/knowledge-base "$HOME/.agents/skills/"
```

确保 `~/.local/bin` 在 PATH 中。复制安装的文件需要在升级时同步更新。也可以只复制 skill，沿用 Python 环境中的命令。新开对话后可以说「用 $knowledge-base 查我收藏的材料里谁提过波动率偏度，附上原文」。

默认服务为 `http://127.0.0.1:8000`，可用 `KB_WEB_PORT` 调整端口，或设 `KB_READER_URL=http://kb.localhost:8787` 使用已有本机网关。后者优先，填写站点根地址。客户端只连接本机，禁用代理和 HTTP 跳转。它只请求两个读取接口，不能限制其他程序直接访问 KB 的其他 API。请将 KB 服务保留在本机。

## Windows 和 WSL 共用一份 skill

在两边都运行 Codex 时，保留 WSL 中的客户端。把上面复制 skill 的步骤改为下列操作，仅首次接通目录时需要建软链接。先确认两个环境的 `.agents/skills` 和 `.codex/skills` 中没有同名的独立安装，避免出现两个入口。

```bash
# 从 WSL 仓库根目录执行，按实际 Windows 用户目录修改
shared="/mnt/c/Users/<用户名>/.agents/skills/shared"
mkdir -p "$shared" "$HOME/.agents/skills"
ln -sT "$shared" "$HOME/.agents/skills/shared"
cp -R skills/knowledge-base "$shared/"
```

以后把两边都能使用的 skill 放在任一侧的 `.agents/skills/shared/<名称>/`。两个目录指向同一份文件，更新一次即可。平台专用 skill 留在原处。不要共享整个 `.codex` 目录。Windows 原生 PowerShell 通过以下命令调用默认 WSL 发行版里的同一个客户端。

```powershell
$reader = (wsl.exe --shell-type login which kb-reader).Trim()
wsl.exe --exec $reader search "波动率 偏度" --scope note
```

只有查询指令和说明文件放在共享目录，资料仍在原来的 KB 数据目录。其他 skill 如果依赖可执行文件或固定路径，也需要分别说明两种运行环境的调用方法。

## 搜索、阅读与导出

```bash
kb-reader search --scope meta --creator "讲者" --after 2026-01-01
kb-reader search --scope meta --creator "讲" --creator-match contains
kb-reader search "波动率 偏度" --scope note --limit 10
kb-reader search "偏度" --scope source --source bilibili_video
kb-reader read ITEM_ID --limit 4000
kb-reader source ITEM_ID --around 12000 --limit 2000
kb-reader export-notes ITEM_ID1 ITEM_ID2 --output-dir ./notes
```

- `GET /api/kb/search` 支持 `q`、`scope`、`creator`、`creator_match`、`source`、`after`、`before`、`offset` 和 `limit`（1–200）。`meta` 支持空查询，`note` 搜笔记，`source` 搜提取后的正文或转写，`all` 搜后两者。日期按上海时间计算，包含起止日。
- 作者筛选与 Library 一致，默认匹配完整显示名，区分大小写，包含从笔记推断的作者。仅知道部分名称时，CLI 加 `--creator-match contains`，HTTP 加 `creator_match=contains`，按连续子串查找，忽略大小写。旧脚本若依赖部分名称匹配，需要显式加此选项。
- 关键词按字面匹配，忽略大小写，空格分词后在同一篇、同一范围内取交集。每个范围每篇显示一处命中，优先展示多个词相邻的位置。结果按发布时间倒序。命令附上的 `url` 能在 Library 打开对应内容。重新提取或改写笔记后，原先的位置可能改变。
- `GET /api/kb/read/{item_id}` 接受 `scope=note|source`、`start`、`limit`（1–64000）。位置从 0 开始，单位为 Unicode 字符。沿用相同范围的 `next_start` 可连续翻页。缺少笔记或原文时返回 404。
- `export-notes` 只保存 Normalize 笔记。可用 `--creator` 代替一组 ID，匹配方式与搜索一致。先用相同条件查 `meta` 确认范围。已有文件或缺少笔记时，保留其他已导出的文件，返回失败清单和非零退出码。
