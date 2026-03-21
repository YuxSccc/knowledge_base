from __future__ import annotations

from datetime import datetime

from _common import default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_with_small_llm, parsed_query_markdown

# USER CONFIG
QUERIES = [
    "战国时代最近一个月对石油的主要判断是什么",
    "过去两周和霍尔木兹海峡有关的内容有哪些",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = ["item_1140cd98e6b2334e", "item_b9b10440ec982764"]
TOP_K = 5
OUTPUT_DIR = default_output_dir("small_llm_query_parse_demo")
API_BASE = "http://127.0.0.1:8000/v1"
API_KEY = ""
# Uncomment one local parser model at a time.
# MODEL_NAME = "Qwen/Qwen3-0.6B"
# MODEL_NAME = "Qwen/Qwen2.5-0.5B-Instruct"
MODEL_NAME = "Qwen/Qwen3-4B"
# MODEL_NAME = "Qwen/Qwen2.5-3B-Instruct"
TEMPERATURE = 0.0
TIMEOUT_SECONDS = 60
BASE_NOW = "2026-03-20T12:00:00+08:00"


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    creators = list_creators()
    _ = datetime.fromisoformat(BASE_NOW)

    results = []
    markdown_parts = []
    for query in QUERIES:
        parsed = parse_query_with_small_llm(
            query,
            creator_records=creators,
            api_base=API_BASE,
            api_key=API_KEY,
            model_name=MODEL_NAME,
            temperature=TEMPERATURE,
            timeout_seconds=TIMEOUT_SECONDS,
        )
        results.append(parsed.to_dict())
        markdown_parts.append(parsed_query_markdown(parsed))

    summary_lines = [
        "这个脚本看的是小模型把整句 query 直接转成 ParsedQuery 的能力。",
        "重点比较它和 rule parser 相比，是否明显更会抽作者、时间和主题。",
        "如果结果常常空字段或乱补字段，小模型不适合做默认 parser。",
    ]
    write_json(output_dir / "results.json", results)
    write_text(
        output_dir / "README.md",
        "# small_llm_query_parse_demo\n\n## 你该怎么看结果\n"
        + "\n".join(f"- {line}" for line in summary_lines)
        + "\n\n"
        + "\n\n".join(markdown_parts)
        + "\n",
    )
    print_brief("small_llm_query_parse_demo", [f"results: {output_dir / 'results.json'}", *summary_lines])


if __name__ == "__main__":
    safe_main(
        "small_llm_query_parse_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
