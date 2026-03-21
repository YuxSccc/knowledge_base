from __future__ import annotations

from datetime import datetime

from _common import build_corpus_units, default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based
from _retrieval import (
    DenseEncoder,
    create_dense_collection,
    prepare_qdrant_output_dir,
    qdrant_client_local,
    query_dense,
    upsert_dense_units,
)

# USER CONFIG
QUERIES = [
    "最近宏观有什么判断"
    # "石油价格短期回调风险",
    # "霍尔木兹海峡重新开通会发生什么",
    # "农业和化工为什么长期看好",
    # "中国经济发展",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = []
TOP_K = 5
OUTPUT_DIR = default_output_dir("qdrant_local_dense_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
CHUNK_TARGET_CHARS = 700
CHUNK_OVERLAP_CHARS = 140
DENSE_BACKEND = "sentence_transformers"
# Comment / uncomment embedding model candidates here.
DENSE_MODEL_NAME = "Qwen/Qwen3-Embedding-0.6B"
# DENSE_MODEL_NAME = "BAAI/bge-m3"
# DENSE_MODEL_NAME = "Qwen/Qwen3-Embedding-4B"
DENSE_DEVICE = "auto"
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
    encoder = DenseEncoder(backend=DENSE_BACKEND, model_name=DENSE_MODEL_NAME, device=DENSE_DEVICE)
    dense_vectors = encoder.embed_documents([unit.text for unit in units])

    qdrant_dir = output_dir / "qdrant_db"
    prepare_qdrant_output_dir(qdrant_dir)
    client = qdrant_client_local(qdrant_dir)
    create_dense_collection(client, collection_name="dense_demo", vector_size=len(dense_vectors[0]))
    upsert_dense_units(client, collection_name="dense_demo", units=units, vectors=dense_vectors)

    creators = list_creators()
    base_now = datetime.fromisoformat(BASE_NOW)
    results = []
    markdown = [
        "# qdrant_local_dense_demo",
        "",
        "## 你该怎么看结果",
        "- 这里只看 dense retrieval，适合评估语义近似能不能单独召回相关文本。",
        "- 重点看：语义很近但作者/时间不对的噪声有多少。",
        "- 如果 dense 能召回主题相近内容，但约束容易漂，就说明后续必须加结构过滤。",
        "",
    ]
    for query in QUERIES:
        parsed = parse_query_rule_based(query, creator_records=creators, base_now=base_now)
        hits = query_dense(
            client,
            collection_name="dense_demo",
            query_vector=encoder.embed_query(parsed.search_text or parsed.raw_query),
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
    print_brief("qdrant_local_dense_demo", [f"results: {output_dir / 'results.json'}"])


if __name__ == "__main__":
    safe_main(
        "qdrant_local_dense_demo",
        OUTPUT_DIR,
        main,
        auto_install=AUTO_INSTALL_MISSING_DEPENDENCIES,
        install_requirements_file="requirements-experiments.txt",
    )
