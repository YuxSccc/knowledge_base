# Experiments Toolbox

这套脚本箱和正式 `kb` 框架隔离，只用于感知工具能力边界。

## 安装

```bash
pip install -r requirements-experiments.txt
```

说明：
- 所有脚本都不走命令行参数。
- 直接打开脚本顶部的 `USER CONFIG` 区域改变量，再运行脚本。
- 运行产物默认写到 `data/tool_cache/experiments/<script_name>/`。
- 部分脚本在缺依赖时会自动执行 `pip install -r requirements-experiments.txt` 后重试一次。

## 解析侧脚本

- `python experiments/dateparser_demo.py`
  看时间表达能否被稳定规范化。

- `python experiments/rapidfuzz_creator_match_demo.py`
  看作者简称、别名是否能收敛到本地 creator。

- `python experiments/gliner_entity_demo.py`
  看 GLiNER 能否从中文财经 query 抽出像样的实体槽位。

- `python experiments/rule_parser_demo.py`
  看不依赖小模型时，最低可用 parser 长什么样。

- `python experiments/small_llm_query_parse_demo.py`
  看小模型把整句 query 转成结构化对象的能力。

- `python experiments/local_llm_query_rewrite_demo.py`
  只看本地 0.6B/3B/4B 小模型能否提取作者、时间、关键词和同义词扩写。

- `python experiments/query_parse_compare_demo.py`
  并排比较 rule / GLiNER / LLM / fallback 组合。

## 检索侧脚本

- `python experiments/qdrant_local_payload_filter_demo.py`
  只看 Qdrant local payload filtering。

- `python experiments/qdrant_local_dense_demo.py`
  只看 dense retrieval。

- `python experiments/qdrant_local_sparse_demo.py`
  只看 Qdrant local sparse/text branch。

- `python experiments/sqlite_fts5_demo.py`
  只看轻量 lexical branch。

- `python experiments/hybrid_rrf_demo.py`
  看 dense + sparse 融合后是否更稳。

- `python experiments/retrieval_compare_demo.py`
  并排比较 dense-only、dense+Qdrant sparse、dense+SQLite FTS5。

## 结果怎么看

- parser 侧重点看：作者、时间、`search_text`、关键词是否干净。
- retrieval 侧重点看：top-k 是否命中你真正关心的作者/时间/主题，而不是只“看起来相关”。
- 如果某条路线的结果经常违反显式约束，就说明那条路线不能直接进正式 ask 流程。
