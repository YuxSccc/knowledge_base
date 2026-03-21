from __future__ import annotations

from datetime import datetime

from _common import build_corpus_units, default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based
from _retrieval import build_sqlite_fts_index, query_sqlite_fts

# USER CONFIG
QUERIES = [
    "石油",
    "霍尔木兹海峡",
    "农业 化工",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = []
TOP_K = 5
OUTPUT_DIR = default_output_dir("sqlite_fts5_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
CHUNK_TARGET_CHARS = 700
CHUNK_OVERLAP_CHARS = 140


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    units = build_corpus_units(
        target_creators=TARGET_CREATORS,
        target_items=TARGET_ITEMS or None,
        chunk_target_chars=CHUNK_TARGET_CHARS,
        chunk_overlap_chars=CHUNK_OVERLAP_CHARS,
    )
    sqlite_db = output_dir / "fts.sqlite"
    build_sqlite_fts_index(sqlite_db, units)

    creators = list_creators()
    base_now = datetime.fromisoformat(BASE_NOW)
    results = []
    markdown = [
        "# sqlite_fts5_demo",
        "",
        "## 你该怎么看结果",
        "- 这是轻量 lexical branch，不依赖额外服务。",
        "- 它最擅长的是关键词命中，不擅长纯语义改写。",
        "- 如果它对中文关键词非常稳，后续 sparse 分支可以优先考虑这条轻量路线。",
        "",
    ]
    for query in QUERIES:
        parsed = parse_query_rule_based(query, creator_records=creators, base_now=base_now)
        hits = query_sqlite_fts(sqlite_db, parsed=parsed, limit=TOP_K)
        results.append({"query": query, "parsed_query": parsed.to_dict(), "hits": hits})
        markdown.append(f"## {query}")
        markdown.append("```json")
        import json

        markdown.append(json.dumps({"parsed_query": parsed.to_dict(), "hits": hits}, ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", results)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("sqlite_fts5_demo", [f"results: {output_dir / 'results.json'}"])


if __name__ == "__main__":
    safe_main(
        "sqlite_fts5_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
    )
