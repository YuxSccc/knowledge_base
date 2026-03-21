from __future__ import annotations

import json

from _common import default_output_dir, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import run_gliner_entities

# USER CONFIG
QUERIES = [
    "战国时代最近一个月对石油和霍尔木兹海峡怎么看",
    "最近有哪些关于伊朗和美国的宏观观点",
    "帮我找最近一个月的石油热点新闻",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = ["item_1140cd98e6b2334e", "item_b9b10440ec982764"]
TOP_K = 5
OUTPUT_DIR = default_output_dir("gliner_entity_demo")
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


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    results = []
    errors = []
    for query in QUERIES:
        try:
            entities = run_gliner_entities(
                query,
                model_name=GLINER_MODEL_NAME,
                labels=GLINER_LABELS,
                threshold=GLINER_THRESHOLD,
            )
            results.append({"query": query, "entities": entities})
        except Exception as exc:  # noqa: BLE001
            errors.append({"query": query, "error": str(exc)})

    summary_lines = [
        "看它能不能抽出作者、商品、国家、主题这类槽位。",
        "如果分数高但槽位经常乱，GLiNER 更适合当候选提取器，而不是最终 parser。",
        "如果中文财经实体基本抽不到，就不值得把它放进默认链路。",
    ]
    markdown = [
        "# gliner_entity_demo",
        "",
        "## 你该怎么看结果",
        *[f"- {line}" for line in summary_lines],
        "",
    ]
    for row in results:
        markdown.append(f"## {row['query']}")
        markdown.append("```json")
        markdown.append(json.dumps(row["entities"], ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")
    if errors:
        markdown.append("## Errors")
        markdown.append("```json")
        markdown.append(json.dumps(errors, ensure_ascii=False, indent=2))
        markdown.append("```")

    write_json(output_dir / "results.json", {"results": results, "errors": errors})
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("gliner_entity_demo", [f"results: {output_dir / 'results.json'}", *summary_lines])


if __name__ == "__main__":
    safe_main(
        "gliner_entity_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
