from __future__ import annotations

from datetime import datetime

from _common import build_corpus_units, default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text
from _parsers import parse_query_rule_based
from _retrieval import (
    DenseEncoder,
    SparseEncoder,
    build_sqlite_fts_index,
    create_hybrid_collection,
    prepare_qdrant_output_dir,
    qdrant_client_local,
    query_dense,
    query_hybrid_rrf_native,
    query_sparse,
    query_sqlite_fts,
    rrf_fuse,
    upsert_hybrid_units,
)

# USER CONFIG
QUERIES = [
    "战国时代最近一个月对石油和霍尔木兹海峡的观点",
    "最近有哪些关于农业和化工的判断",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = []
TOP_K = 5
OUTPUT_DIR = default_output_dir("hybrid_rrf_demo")
BASE_NOW = "2026-03-20T12:00:00+08:00"
CHUNK_TARGET_CHARS = 700
CHUNK_OVERLAP_CHARS = 140
DENSE_BACKEND = "sentence_transformers"
# DENSE_MODEL_NAME = "BAAI/bge-m3"
DENSE_MODEL_NAME = "Qwen/Qwen3-Embedding-0.6B"
# DENSE_MODEL_NAME = "Qwen/Qwen3-Embedding-4B"
DENSE_DEVICE = "auto"
SPARSE_BRANCH = "qdrant_sparse"  # qdrant_sparse | sqlite_fts5
SPARSE_MODEL_NAME = "Qdrant/bm25"
USE_QDRANT_NATIVE_FUSION = True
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
    dense_encoder = DenseEncoder(backend=DENSE_BACKEND, model_name=DENSE_MODEL_NAME, device=DENSE_DEVICE)
    dense_vectors = dense_encoder.embed_documents([unit.text for unit in units])

    sparse_encoder = SparseEncoder(model_name=SPARSE_MODEL_NAME)
    sparse_vectors = sparse_encoder.embed_documents([unit.text for unit in units])

    qdrant_dir = output_dir / "qdrant_db"
    prepare_qdrant_output_dir(qdrant_dir)
    client = qdrant_client_local(qdrant_dir)
    create_hybrid_collection(client, collection_name="hybrid_demo", vector_size=len(dense_vectors[0]))
    upsert_hybrid_units(
        client,
        collection_name="hybrid_demo",
        units=units,
        dense_vectors=dense_vectors,
        sparse_vectors=sparse_vectors,
    )

    sqlite_db = output_dir / "fts.sqlite"
    if SPARSE_BRANCH == "sqlite_fts5":
        build_sqlite_fts_index(sqlite_db, units)

    creators = list_creators()
    base_now = datetime.fromisoformat(BASE_NOW)
    results = []
    markdown = [
        "# hybrid_rrf_demo",
        "",
        "## 你该怎么看结果",
        "- 先看 dense 和 sparse 各自召回的偏差，再看 fusion 后有没有把更合理的结果提上来。",
        "- 如果 hybrid 的 top-k 比 dense-only 稳，说明关键词分支有价值。",
        "- 如果 hybrid 没明显改善，后续稀疏分支可以延后。",
        "",
    ]

    for query in QUERIES:
        parsed = parse_query_rule_based(query, creator_records=creators, base_now=base_now)
        dense_hits = query_dense(
            client,
            collection_name="hybrid_demo",
            query_vector=dense_encoder.embed_query(parsed.search_text or parsed.raw_query),
            limit=TOP_K,
            parsed=parsed,
        )
        if SPARSE_BRANCH == "qdrant_sparse":
            sparse_hits = query_sparse(
                client,
                collection_name="hybrid_demo",
                sparse_query=sparse_encoder.embed_query(parsed.search_text or parsed.raw_query),
                limit=TOP_K,
                parsed=parsed,
            )
            native_hits = []
            if USE_QDRANT_NATIVE_FUSION:
                native_hits = query_hybrid_rrf_native(
                    client,
                    collection_name="hybrid_demo",
                    dense_query=dense_encoder.embed_query(parsed.search_text or parsed.raw_query),
                    sparse_query=sparse_encoder.embed_query(parsed.search_text or parsed.raw_query),
                    limit=TOP_K,
                    parsed=parsed,
                )
        else:
            sparse_hits = query_sqlite_fts(sqlite_db, parsed=parsed, limit=TOP_K)
            native_hits = []

        fused_hits = rrf_fuse([dense_hits, sparse_hits], limit=TOP_K)
        row = {
            "query": query,
            "parsed_query": parsed.to_dict(),
            "dense_hits": dense_hits,
            "sparse_hits": sparse_hits,
            "fused_hits": fused_hits,
            "qdrant_native_hybrid_hits": native_hits,
        }
        results.append(row)
        markdown.append(f"## {query}")
        markdown.append("```json")
        import json

        markdown.append(json.dumps(row, ensure_ascii=False, indent=2))
        markdown.append("```")
        markdown.append("")

    write_json(output_dir / "results.json", results)
    write_text(output_dir / "README.md", "\n".join(markdown).strip() + "\n")
    print_brief("hybrid_rrf_demo", [f"results: {output_dir / 'results.json'}"])


if __name__ == "__main__":
    safe_main(
        "hybrid_rrf_demo",
        OUTPUT_DIR,
        main,
        auto_install=AUTO_INSTALL_MISSING_DEPENDENCIES,
        install_requirements_file="requirements-experiments.txt",
    )
