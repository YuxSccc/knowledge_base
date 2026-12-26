# 资料状态、任务进度与中断恢复

同一条资料可以参与多次任务。Library 显示资料当前缺什么，Add 记录某一次运行发生了什么。例如一次 Index 失败后，CLI 补好了索引，旧任务保留失败记录，Library 则显示 Ready。再次重试旧任务不会重复索引已经完成的版本。

## 从哪里继续

| 现有结果 | 继续处理的起点 |
| --- | --- |
| 原件尚未提取，或来源下载失败 | Extract。B 站、YouTube 和小红书回放如缺原件，先尝试按原 ID 补下载 |
| 已有提取文本，笔记缺失或上次生成失败 | Normalize，沿用资料的整理模式 |
| 已有成功笔记，本地索引缺失、失败或版本落后 | Index |
| 成功笔记与本地索引版本相符 | 无需继续 |

Library 只读 SQLite 摘要。点击「继续」后，后台排队，执行时仅对选中的资料检查本地文件，先处理上次未完成的提取。可用的转写 JSON 能生成文本，可复用的 V3 笔记能恢复记录。缺少这些结果和输入文本时，才回到 Extract。缺少本地原件或腾讯会议下载请求时，需要用户补充输入。

Add 的 Resume item 带上原任务 ID，保留原来关闭的阶段。Extract 可能在写出文本后才报错，Series 也没有单独的持久化状态，这两种重试会参考原失败步骤。失败只阻止该条资料的后续步骤。同一任务中的其他资料可以继续处理。

## 代码职责

| 修改目的 | 维护位置 |
| --- | --- |
| 修改资料状态、提示和建议起点 | [item_status.py](../src/personal_kb/item_status.py) 的 `item_health`。列表、详情和继续任务共用此判断 |
| 修改阶段顺序、返回值含义、进度与重试规则 | [job_status.py](../src/personal_kb/job_status.py)。只处理已有数据，不访问数据库或文件 |
| 排队、取消、执行和保存本次任务步骤 | [server_jobs.py](../src/personal_kb/server_jobs.py)。页面展示 `progress`，不从原始结果重算阶段 |
| 加载设置、组合服务、解析 CLI 目标 | [app.py](../src/personal_kb/app.py)。后台传已确定的资料 ID。同名目录可用显式路径 `./item_…` |
| 提取结果的暂存、替换与中断恢复 | [extract.py](../src/personal_kb/extract.py)。未准备好时恢复旧状态，已准备好时完成替换 |
| 保存、复用和移除笔记，写回 Series 元数据 | [normalization/notes.py](../src/personal_kb/normalization/notes.py)。调用方持有单项笔记锁，Series 写回先核对版本 |
| 删除资料、手动删笔记、重新提取后清理旧结果 | [item_cleanup.py](../src/personal_kb/item_cleanup.py)。索引暂时无法清理时沿用现有待清理队列 |

同时需要多把锁时按单项提取锁、索引锁、单项笔记锁的顺序获取。删除整条资料后，仍持有旧快照的 Extract 跳过该项。单独删除笔记保留原件和提取文本。下次 Normalize 遇到数据库已有成功 V3 笔记、仅缺结构化文件时，只补文件并保留原版本和索引。

## 接口约定

`POST /api/items/{item_id}/resume` 支持以下请求。

- 空请求体或 `{}` 按资料当前状态继续。
- `{"retry_job_id":"原任务 ID"}` 重试该任务中的指定失败项。
- 老客户端显式传 `extract`、`normalize`、`classify_series` 或 `index` 时，仍按指定开关执行，省略的开关默认开启。不要混用 `retry_job_id`。

相同的自动请求已经在排队或执行时返回原任务。资料或原任务不存在返回 404。资料已经完成、重试目标不匹配或与正在执行的自动请求冲突时返回 409。混用字段或字段拼写错误返回 422。

刷新页面保留任务历史，服务重启会清空历史和队列。重启后可从 Library 按已保存结果逐项继续，无法还原原任务单独关闭的阶段。取消请求在步骤边界生效，已完成的结果保留。

## 修改后的检查

新增来源或步骤时，先用测试覆盖成功、可复用、失败和应停止处理的返回值。用混合成败的合集验证进度、后续步骤和重试目标一致。涉及写入或删除时，再验证中断后继续、旧快照和索引清理。所有写操作使用临时资料库。

```bash
PYTHONPATH=src python3 -m pytest -q tests/test_item_status.py tests/test_job_failures.py \
  tests/test_auto_resume.py tests/test_item_targets.py tests/test_job_resume.py \
  tests/test_normalize_batch.py tests/test_offline_cleanup.py tests/test_series.py
(cd web && node --test tests/add.test.mjs tests/library.test.mjs)
```
