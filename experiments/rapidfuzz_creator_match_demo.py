from __future__ import annotations

from _common import default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import match_creators

# USER CONFIG
QUERIES = [
    "战国时代",
    "姜汁汽水",
    "战国时代姜汁汽水",
    "红警HBK08",
    "红警",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = ["item_1140cd98e6b2334e", "item_b9b10440ec982764"]
TOP_K = 5
OUTPUT_DIR = default_output_dir("rapidfuzz_creator_match_demo")
SCORE_CUTOFF = 40.0


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    creators = list_creators()
    results = []
    for query in QUERIES:
        results.append(
            {
                "query": query,
                "matches": match_creators(query, creators, top_n=TOP_K, score_cutoff=SCORE_CUTOFF),
            }
        )

    summary_lines = [
        "看 top-1 是否能稳定回到你想要的作者。",
        "如果 '战国时代'、'姜汁汽水' 这类简称都能收敛到同一个 creator，说明作者过滤可以先靠词典+模糊匹配。",
        "如果错配很多，后续 ask parser 就需要 GLiNER 或小模型兜底。",
    ]
    markdown = [
        "# rapidfuzz_creator_match_demo",
        "",
        "## 你该怎么看结果",
        *[f"- {line}" for line in summary_lines],
        "",
    ]
    for row in results:
        markdown.append(f"## {row['query']}")
        markdown.append("```json")
        import json

        markdown.append(json.dumps(row["matches"], ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", results)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("rapidfuzz_creator_match_demo", [f"results: {output_dir / 'results.json'}", *summary_lines])


if __name__ == "__main__":
    safe_main(
        "rapidfuzz_creator_match_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
