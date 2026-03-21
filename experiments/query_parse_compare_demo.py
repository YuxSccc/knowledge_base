from __future__ import annotations

import json
from datetime import datetime

from _common import default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based, parse_query_with_small_llm

# USER CONFIG
QUERIES = [
    "战国时代最近一个月对石油是什么观点",
    "最近1个月有哪些关于石油的热点新闻",
    "姜汁汽水最近怎么看霍尔木兹海峡和油价",
    "红警HBK08最近的视频主要在讲什么",
    "最近有哪些关于农业和化工的判断",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = ["item_1140cd98e6b2334e", "item_b9b10440ec982764"]
TOP_K = 5
OUTPUT_DIR = default_output_dir("query_parse_compare_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
GLINER_MODEL_NAME = "urchade/gliner_multi-v2.1"
GLINER_LABELS = [
    "creator name",
    "market topic",
    "country or region",
    "commodity or asset",
    "institution or organization",
    "source type",
]
GLINER_THRESHOLD = 0.2
API_BASE = "http://127.0.0.1:8000/v1"
API_KEY = ""
# MODEL_NAME = "Qwen/Qwen3-0.6B"
# MODEL_NAME = "Qwen/Qwen2.5-0.5B-Instruct"
MODEL_NAME = "Qwen/Qwen3-4B"
# MODEL_NAME = "Qwen/Qwen2.5-3B-Instruct"
TEMPERATURE = 0.0


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    creators = list_creators()
    base_now = datetime.fromisoformat(BASE_NOW)

    comparisons = []
    markdown = [
        "# query_parse_compare_demo",
        "",
        "## 你该怎么看结果",
        "- 对比四种 parser 结果是否都能支撑本地检索。",
        "- 重点看 creator / 时间 / search_text / keywords。",
        "- 如果 rule parser 已经够稳，小模型只需要做 fallback。",
        "",
    ]

    for query in QUERIES:
        rule = parse_query_rule_based(query, creator_records=creators, base_now=base_now)
        rule_gliner = parse_query_rule_based(
            query,
            creator_records=creators,
            base_now=base_now,
            use_gliner=True,
            gliner_model_name=GLINER_MODEL_NAME,
            gliner_labels=GLINER_LABELS,
            gliner_threshold=GLINER_THRESHOLD,
        )
        llm = parse_query_with_small_llm(
            query,
            creator_records=creators,
            api_base=API_BASE,
            api_key=API_KEY,
            model_name=MODEL_NAME,
            temperature=TEMPERATURE,
        )
        llm_fallback = llm if llm.parser_confidence not in {"low", "unknown"} else rule_gliner
        row = {
            "query": query,
            "rule": rule.to_dict(),
            "rule_plus_gliner": rule_gliner.to_dict(),
            "rule_plus_llm": llm.to_dict(),
            "rule_plus_gliner_plus_llm_fallback": llm_fallback.to_dict(),
        }
        comparisons.append(row)

        markdown.append(f"## {query}")
        for key in ["rule", "rule_plus_gliner", "rule_plus_llm", "rule_plus_gliner_plus_llm_fallback"]:
            markdown.append(f"### {key}")
            markdown.append("```json")
            markdown.append(json.dumps(row[key], ensure_ascii=False, indent=2))
            markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", comparisons)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief(
        "query_parse_compare_demo",
        [
            f"results: {output_dir / 'results.json'}",
            "重点看四种 parser 的 creator / 时间 / search_text 是否收敛到类似结果。",
        ],
    )


if __name__ == "__main__":
    safe_main(
        "query_parse_compare_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
