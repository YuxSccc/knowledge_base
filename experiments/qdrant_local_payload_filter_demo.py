from __future__ import annotations

from datetime import datetime

from _common import build_corpus_units, default_output_dir, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based
from _retrieval import prepare_qdrant_output_dir, qdrant_client_local

# USER CONFIG
QUERIES = [
    "只看战国时代最近一个月的视频",
    "只看关于石油的内容",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = []
TOP_K = 10
OUTPUT_DIR = default_output_dir("qdrant_local_payload_filter_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
CHUNK_TARGET_CHARS = 700
CHUNK_OVERLAP_CHARS = 140
AUTO_INSTALL_MISSING_DEPENDENCIES = True


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    corpus = build_corpus_units(
        target_creators=TARGET_CREATORS,
        target_items=TARGET_ITEMS or None,
        chunk_target_chars=CHUNK_TARGET_CHARS,
        chunk_overlap_chars=CHUNK_OVERLAP_CHARS,
    )

    qdrant_dir = output_dir / "qdrant_db"
    prepare_qdrant_output_dir(qdrant_dir)
    client = qdrant_client_local(qdrant_dir)

    from qdrant_client import models

    collection_name = "payload_filter_demo"
    if client.collection_exists(collection_name):
        client.delete_collection(collection_name)
    client.create_collection(
        collection_name=collection_name,
        vectors_config={"stub": models.VectorParams(size=1, distance=models.Distance.COSINE)},
    )
    client.upsert(
        collection_name=collection_name,
        points=[
            models.PointStruct(id=index, vector={"stub": [0.0]}, payload={**unit.to_payload(), "text": unit.text})
            for index, unit in enumerate(corpus, start=1)
        ],
        wait=True,
    )

    creators = [{"creator_id": "", "display_name": name} for name in sorted({unit.creator for unit in corpus})]
    base_now = datetime.fromisoformat(BASE_NOW)
    results = []
    markdown = [
        "# qdrant_local_payload_filter_demo",
        "",
        "## 你该怎么看结果",
        "- 这里不看语义召回，只看 Qdrant local payload filtering。",
        "- 重点看作者、时间范围、来源这些显式条件能不能先筛掉明显无关内容。",
        "- 如果结构过滤已经有效，向量库就不用承担这些精确约束。",
        "",
    ]

    for query in QUERIES:
        parsed = parse_query_rule_based(query, creator_records=creators, base_now=base_now)
        from _retrieval import build_qdrant_filter, normalize_query_filters

        response, _ = client.scroll(
            collection_name=collection_name,
            scroll_filter=build_qdrant_filter(normalize_query_filters(parsed)),
            with_payload=True,
            limit=TOP_K,
        )
        hits = [dict(point.payload or {}) for point in response]
        results.append({"query": query, "parsed_query": parsed.to_dict(), "hits": hits})
        markdown.append(f"## {query}")
        markdown.append("```json")
        import json

        markdown.append(json.dumps({"parsed_query": parsed.to_dict(), "hits": hits}, ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", results)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("qdrant_local_payload_filter_demo", [f"results: {output_dir / 'results.json'}"])


if __name__ == "__main__":
    safe_main(
        "qdrant_local_payload_filter_demo",
        OUTPUT_DIR,
        main,
        auto_install=AUTO_INSTALL_MISSING_DEPENDENCIES,
        install_requirements_file="requirements-experiments.txt",
    )
