from __future__ import annotations

from datetime import datetime

from _common import default_output_dir, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import extract_time_range

# USER CONFIG
QUERIES = [
    "最近一个月",
    "最近三个月关于石油",
    "过去两周霍尔木兹海峡",
    "上周战国时代讲了什么",
    "战国时代最近的观点是什么",
    "本月石油热点",
    "今年以来黄金观点",
    "昨天的新闻",
    "最近"
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = ["item_1140cd98e6b2334e", "item_b9b10440ec982764"]
TOP_K = 5
OUTPUT_DIR = default_output_dir("dateparser_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    base_now = datetime.fromisoformat(BASE_NOW)
    results = []
    for query in QUERIES:
        parsed = extract_time_range(query, base_now=base_now)
        results.append({"query": query, "time_parse": parsed})

    summary_lines = [
        "这个脚本只看时间表达，不看作者和主题。",
        "重点看 matched_phrases 是否抓对，published_at_gte/lte 是否落在你预期的时间窗。",
        "如果某种表达没有被吃掉，后续 rule parser 里就需要补规则，而不是指望向量库理解它。",
    ]
    markdown = [
        "# dateparser_demo",
        "",
        "## 你该怎么看结果",
        *[f"- {line}" for line in summary_lines],
        "",
    ]
    for row in results:
        markdown.append(f"## {row['query']}")
        markdown.append("```json")
        import json

        markdown.append(json.dumps(row["time_parse"], ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", results)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("dateparser_demo", [f"results: {output_dir / 'results.json'}", *summary_lines])


if __name__ == "__main__":
    safe_main(
        "dateparser_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
