from __future__ import annotations

from datetime import datetime

from _common import default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based, parsed_query_markdown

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
OUTPUT_DIR = default_output_dir("rule_parser_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
USE_GLINER = False
GLINER_MODEL_NAME = "urchade/gliner_small-v2.1"
GLINER_LABELS = ["creator", "topic", "country", "commodity", "institution", "source_type"]
GLINER_THRESHOLD = 0.35


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    creators = list_creators()
    base_now = datetime.fromisoformat(BASE_NOW)

    results = []
    markdown_parts = []
    for query in QUERIES:
        parsed = parse_query_rule_based(
            query,
            creator_records=creators,
            base_now=base_now,
            use_gliner=USE_GLINER,
            gliner_model_name=GLINER_MODEL_NAME,
            gliner_labels=GLINER_LABELS,
            gliner_threshold=GLINER_THRESHOLD,
        )
        results.append(parsed.to_dict())
        markdown_parts.append(parsed_query_markdown(parsed))

    summary_lines = [
        "这是最低可用 parser，不依赖小模型。",
        "重点看作者、时间、search_text、keywords 是否够干净，是否已经能支撑本地检索。",
        "如果结果已经稳定，后续小模型只需要做 fallback，不必一开始就上模型。",
    ]
    write_json(output_dir / "results.json", results)
    write_text(
        output_dir / "README.md",
        "# rule_parser_demo\n\n## 你该怎么看结果\n"
        + "\n".join(f"- {line}" for line in summary_lines)
        + "\n\n"
        + "\n\n".join(markdown_parts)
        + "\n",
    )
    print_brief("rule_parser_demo", [f"results: {output_dir / 'results.json'}", *summary_lines])


if __name__ == "__main__":
    safe_main(
        "rule_parser_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
