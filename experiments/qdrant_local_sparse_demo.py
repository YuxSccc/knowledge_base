from __future__ import annotations

from datetime import datetime

from _common import build_corpus_units, default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based
from _retrieval import (
    SparseEncoder,
    create_sparse_collection,
    prepare_qdrant_output_dir,
    qdrant_client_local,
    query_sparse,
    upsert_sparse_units,
)

# USER CONFIG
QUERIES = [
    "石油",
    "霍尔木兹海峡",
    "农业 化工",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = []
TOP_K = 5
OUTPUT_DIR = default_output_dir("qdrant_local_sparse_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
CHUNK_TARGET_CHARS = 700
CHUNK_OVERLAP_CHARS = 140
SPARSE_MODEL_NAME = "Qdrant/bm25"
AUTO_INSTALL_MISSING_DEPENDENCIES = True


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    units = build_corpus_units(
        target_creators=TARGET_CREATORS,
        target_items=TARGET_ITEMS or None,
        chunk_target_chars=CHUNK_TARGET_CHARS,
        chunk_overlap_chars=CHUNK_OVERLAP_CHARS,
    )
    encoder = SparseEncoder(model_name=SPARSE_MODEL_NAME)
    sparse_vectors = encoder.embed_documents([unit.text for unit in units])

    qdrant_dir = output_dir / "qdrant_db"
    prepare_qdrant_output_dir(qdrant_dir)
    client = qdrant_client_local(qdrant_dir)
    create_sparse_collection(client, collection_name="sparse_demo")
    upsert_sparse_units(client, collection_name="sparse_demo", units=units, sparse_vectors=sparse_vectors)

    creators = list_creators()
    base_now = datetime.fromisoformat(BASE_NOW)
    results = []
    markdown = [
        "# qdrant_local_sparse_demo",
        "",
        "## 你该怎么看结果",
        "- 这里只看 Qdrant local sparse/text branch 的中文表现。",
        "- 重点看关键词命中是否稳定，是否明显依赖字面重合。",
        "- 如果中文关键词命中弱或结果漂，后续 sparse 分支就不该锁死在这一条路上。",
        "",
    ]
    for query in QUERIES:
        parsed = parse_query_rule_based(query, creator_records=creators, base_now=base_now)
        hits = query_sparse(
            client,
            collection_name="sparse_demo",
            sparse_query=encoder.embed_query(parsed.search_text or parsed.raw_query),
            limit=TOP_K,
            parsed=parsed,
        )
        results.append({"query": query, "parsed_query": parsed.to_dict(), "hits": hits})
        markdown.append(f"## {query}")
        markdown.append("```json")
        import json

        markdown.append(json.dumps({"parsed_query": parsed.to_dict(), "hits": hits}, ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", results)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("qdrant_local_sparse_demo", [f"results: {output_dir / 'results.json'}"])


if __name__ == "__main__":
    safe_main(
        "qdrant_local_sparse_demo",
        OUTPUT_DIR,
        main,
        auto_install=AUTO_INSTALL_MISSING_DEPENDENCIES,
        install_requirements_file="requirements-experiments.txt",
    )
