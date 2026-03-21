from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from datetime import datetime
from typing import Any

from _common import default_output_dir, list_creators, print_brief, resolve_output_dir, safe_main, setup_logging, write_json, write_text

logger = logging.getLogger("experiments.local_llm_query_rewrite_demo")

# USER CONFIG
QUERIES = [
    "战国时代最近一个月对石油的主要判断是什么",
    "姜汁汽水最近怎么看霍尔木兹海峡和油价",
    "最近两周有哪些和农业化工相关的内容",
    "红警HBK08最近主要在讲什么",
]
TARGET_CREATORS = ["战国时代_姜汁汽水", "红警HBK08"]
TARGET_ITEMS = ["item_1140cd98e6b2334e", "item_b9b10440ec982764"]
TOP_K = 5
OUTPUT_DIR = default_output_dir("local_llm_query_rewrite_demo")
BASE_NOW = "2026-03-21T12:00:00+08:00"

# One local model at a time. Keep the unused options commented out.
MODEL_NAME = "Qwen/Qwen3.5-4B"
# MODEL_NAME = "Qwen/Qwen2.5-3B-Instruct"
# MODEL_NAME = "Qwen/Qwen3-0.6B"
# MODEL_NAME = "Qwen/Qwen2.5-0.5B-Instruct"

MAX_NEW_TOKENS = 320
TEMPERATURE = 0.0
DO_SAMPLE = False
DEVICE = "auto"
DTYPE = "auto"
ENABLE_THINKING = False
LOAD_IN_4BIT = True
BNB_4BIT_QUANT_TYPE = "nf4"
BNB_4BIT_USE_DOUBLE_QUANT = True


def _maybe_cuda_sync() -> None:
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.synchronize()
    except Exception:  # noqa: BLE001
        return


def _format_seconds(value: float) -> float:
    return round(value, 3)


def _mb(value: int | float) -> float:
    return round(float(value) / (1024 * 1024), 1)


def _nvidia_smi_snapshot() -> dict[str, Any]:
    try:
        completed = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except Exception:  # noqa: BLE001
        return {}
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        return {}
    parts = [part.strip() for part in lines[0].split(",")]
    if len(parts) != 4:
        return {"raw": lines[0]}
    return {
        "device_name": parts[0],
        "total_mb": int(parts[1]),
        "used_mb": int(parts[2]),
        "utilization_gpu_pct": int(parts[3]),
    }


def _torch_cuda_snapshot() -> dict[str, Any]:
    try:
        import torch

        if not torch.cuda.is_available():
            return {"cuda_available": False}
        device_index = torch.cuda.current_device()
        return {
            "cuda_available": True,
            "device_index": device_index,
            "device_name": torch.cuda.get_device_name(device_index),
            "allocated_mb": _mb(torch.cuda.memory_allocated(device_index)),
            "reserved_mb": _mb(torch.cuda.memory_reserved(device_index)),
            "max_allocated_mb": _mb(torch.cuda.max_memory_allocated(device_index)),
            "max_reserved_mb": _mb(torch.cuda.max_memory_reserved(device_index)),
        }
    except Exception as exc:  # noqa: BLE001
        return {"cuda_snapshot_error": str(exc)}


def _gpu_snapshot() -> dict[str, Any]:
    return {
        "torch_cuda": _torch_cuda_snapshot(),
        "nvidia_smi": _nvidia_smi_snapshot(),
    }


def _reset_cuda_peak_stats() -> None:
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
    except Exception:  # noqa: BLE001
        return


def _extract_json_block(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found in model response")
    return json.loads(cleaned[start : end + 1])


def _load_local_chat_model(
    model_name: str,
    *,
    dtype: str,
    device: str,
    load_in_4bit: bool,
    bnb_4bit_quant_type: str,
    bnb_4bit_use_double_quant: bool,
):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    if dtype == "auto":
        torch_dtype = "auto"
    elif dtype == "float16":
        torch_dtype = torch.float16
    elif dtype == "bfloat16":
        torch_dtype = torch.bfloat16
    else:
        torch_dtype = torch.float32

    tokenizer = AutoTokenizer.from_pretrained(model_name, trust_remote_code=True)
    model_kwargs: dict[str, Any] = {
        "torch_dtype": torch_dtype,
        "trust_remote_code": True,
    }
    if load_in_4bit and torch.cuda.is_available():
        model_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type=bnb_4bit_quant_type,
            bnb_4bit_use_double_quant=bnb_4bit_use_double_quant,
            bnb_4bit_compute_dtype=torch.float16,
        )
    if device == "auto":
        model_kwargs["device_map"] = "auto"
    model = AutoModelForCausalLM.from_pretrained(model_name, **model_kwargs)
    return tokenizer, model


def _run_local_chat(
    tokenizer,
    model,
    *,
    system_prompt: str,
    user_prompt: str,
    max_new_tokens: int,
    temperature: float,
    do_sample: bool,
    enable_thinking: bool,
) -> tuple[str, dict[str, Any]]:
    import torch

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    prompt_text = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=enable_thinking,
    )
    prompt_token_count = len(tokenizer(prompt_text, add_special_tokens=False)["input_ids"])
    inputs = tokenizer(prompt_text, return_tensors="pt")
    try:
        model_device = next(model.parameters()).device
        inputs = {key: value.to(model_device) for key, value in inputs.items()}
    except StopIteration:
        pass
    _maybe_cuda_sync()
    _reset_cuda_peak_stats()
    before_snapshot = _gpu_snapshot()
    started_at = time.perf_counter()

    generation_kwargs = {
        "max_new_tokens": max_new_tokens,
        "do_sample": do_sample,
        "pad_token_id": tokenizer.eos_token_id,
    }
    if do_sample:
        generation_kwargs["temperature"] = temperature
    with torch.no_grad():
        outputs = model.generate(**inputs, **generation_kwargs)
    _maybe_cuda_sync()
    elapsed_seconds = time.perf_counter() - started_at
    after_snapshot = _gpu_snapshot()
    generated_ids = outputs[0][inputs["input_ids"].shape[1] :]
    response_text = tokenizer.decode(generated_ids, skip_special_tokens=True).strip()
    completion_token_count = int(generated_ids.shape[-1])
    metrics = {
        "elapsed_seconds": _format_seconds(elapsed_seconds),
        "prompt_tokens": prompt_token_count,
        "completion_tokens": completion_token_count,
        "total_tokens": prompt_token_count + completion_token_count,
        "tokens_per_second": _format_seconds(completion_token_count / elapsed_seconds) if elapsed_seconds > 0 else None,
        "gpu_before": before_snapshot,
        "gpu_after": after_snapshot,
    }
    return response_text, metrics


def _query_rewrite_prompt(query: str, creator_names: list[str], base_now: str) -> tuple[str, str]:
    system_prompt = (
        "你是一个中文知识库检索 query 改写器。"
        "你的任务不是回答问题，而是把用户 query 转成适合本地检索的 JSON。"
        "只能输出 JSON，不要输出解释。"
        "creator 必须是已知作者显示名中的一个完整字符串，绝对不要输出 mid、数字 id、URL、昵称或缩写。"
        "如果作者不确定，creator 置空。"
        "如果时间范围不确定，published_at_gte/published_at_lte 置空。"
        "像“最近”这种模糊时间，不要硬翻译成今天；拿不准就保留 time_phrase，并把时间范围留空。"
        "关键词要短，尽量是检索友好的名词短语。"
        "expanded_keywords 用来做同义词或相关词扩写，但不要胡乱发散。"
    )
    user_prompt = (
        f"当前时间基准: {base_now}\n"
        f"已知作者列表: {creator_names}\n\n"
        "输出 JSON schema:\n"
        "{\n"
        '  "creator": "",\n'
        '  "time_phrase": "",\n'
        '  "published_at_gte": "",\n'
        '  "published_at_lte": "",\n'
        '  "keywords": [],\n'
        '  "expanded_keywords": [],\n'
        '  "search_text": "",\n'
        '  "intent": "",\n'
        '  "confidence": "low|medium|high",\n'
        '  "notes": ""\n'
        "}\n\n"
        "要求:\n"
        "1. creator 只能从已知作者列表里挑一个最可能的完整显示名，或留空。\n"
        "2. 严禁输出作者 mid、数字 id、主页 URL、别名、简称。\n"
        "3. 对于“最近一个月/两周/上个月/今年以来”这类表达，尽量换成 ISO 8601 时间范围。\n"
        "4. 仅当时间表达足够明确时才填写 published_at_gte/lte；像“最近”这种模糊词请留空。\n"
        "5. 如果 query 里写“战国时代”或“姜汁汽水”，而已知作者列表中有“战国时代_姜汁汽水”，creator 应输出“战国时代_姜汁汽水”。\n"
        "6. 如果 query 里写“红警”或“HBK08”，而已知作者列表中有“红警HBK08”，creator 应输出“红警HBK08”。\n"
        "7. keywords 只保留最关键的 3-8 个检索词。\n"
        "8. expanded_keywords 写和检索最相关的近义词、别称、上位词或下位词，不要超过 10 个。\n"
        "9. search_text 是去掉问句壳子、作者、时间后的核心检索文本。\n"
        "10. 不要回答原问题。\n\n"
        "示例 1:\n"
        "Query: 战国时代最近一个月对石油的主要判断是什么\n"
        "Output:\n"
        "{\n"
        '  "creator": "战国时代_姜汁汽水",\n'
        '  "time_phrase": "最近一个月",\n'
        '  "published_at_gte": "2026-02-21T12:00:00+08:00",\n'
        '  "published_at_lte": "2026-03-21T12:00:00+08:00",\n'
        '  "keywords": ["石油", "观点", "判断"],\n'
        '  "expanded_keywords": ["原油", "油价", "能源", "石化"],\n'
        '  "search_text": "石油 观点 判断",\n'
        '  "intent": "作者近期观点汇总",\n'
        '  "confidence": "high",\n'
        '  "notes": "作者明确，时间明确"\n'
        "}\n\n"
        "示例 2:\n"
        "Query: 最近两周有哪些和农业化工相关的内容\n"
        "Output:\n"
        "{\n"
        '  "creator": "",\n'
        '  "time_phrase": "最近两周",\n'
        '  "published_at_gte": "2026-03-07T12:00:00+08:00",\n'
        '  "published_at_lte": "2026-03-21T12:00:00+08:00",\n'
        '  "keywords": ["农业", "化工"],\n'
        '  "expanded_keywords": ["农产品", "化肥", "石化", "化学品"],\n'
        '  "search_text": "农业 化工",\n'
        '  "intent": "主题时间窗检索",\n'
        '  "confidence": "medium",\n'
        '  "notes": "没有明确作者"\n'
        "}\n\n"
        "示例 3:\n"
        "Query: 姜汁汽水最近怎么看霍尔木兹海峡和油价\n"
        "Output:\n"
        "{\n"
        '  "creator": "战国时代_姜汁汽水",\n'
        '  "time_phrase": "最近",\n'
        '  "published_at_gte": "",\n'
        '  "published_at_lte": "",\n'
        '  "keywords": ["霍尔木兹海峡", "油价"],\n'
        '  "expanded_keywords": ["霍尔木兹", "海峡封锁", "原油", "石油价格"],\n'
        '  "search_text": "霍尔木兹海峡 油价",\n'
        '  "intent": "作者近期观点汇总",\n'
        '  "confidence": "medium",\n'
        '  "notes": "时间表达偏模糊，未强行归一化"\n'
        "}\n\n"
        f"Query: {query}\n"
        "Output:"
    )
    return system_prompt, user_prompt


def _markdown_result(query: str, parsed: dict[str, Any], raw_response: str) -> str:
    lines = [f"# Query: {query}", ""]
    lines.append("## Parsed JSON")
    lines.append("```json")
    lines.append(json.dumps(parsed, ensure_ascii=False, indent=2))
    lines.append("```")
    lines.append("")
    lines.append("## 你该怎么看")
    lines.append(f"- creator: {parsed.get('creator') or '空'}")
    lines.append(
        f"- 时间范围: {parsed.get('published_at_gte') or '空'} -> {parsed.get('published_at_lte') or '空'}"
    )
    lines.append(f"- keywords: {parsed.get('keywords') or []}")
    lines.append(f"- expanded_keywords: {parsed.get('expanded_keywords') or []}")
    lines.append(f"- search_text: {parsed.get('search_text') or '空'}")
    lines.append(f"- confidence: {parsed.get('confidence') or '空'}")
    if not parsed:
        lines.append("- parse_status: 这次没有成功解析成 JSON，请直接看 Raw Response")
    lines.append("")
    lines.append("## Raw Response")
    lines.append("```text")
    lines.append(raw_response)
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def _markdown_metrics(load_metrics: dict[str, Any], query_metrics: list[dict[str, Any]]) -> str:
    lines = ["## 运行统计", ""]
    lines.append("### 模型加载")
    lines.append("```json")
    lines.append(json.dumps(load_metrics, ensure_ascii=False, indent=2))
    lines.append("```")
    lines.append("")
    lines.append("### 单条 Query 推理")
    lines.append("```json")
    lines.append(json.dumps(query_metrics, ensure_ascii=False, indent=2))
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    setup_logging()
    output_dir = resolve_output_dir(OUTPUT_DIR)
    creators = list_creators()
    creator_names = [row["display_name"] for row in creators]
    _ = datetime.fromisoformat(BASE_NOW)

    logger.info("loading local query rewrite model model=%s", MODEL_NAME)
    _maybe_cuda_sync()
    _reset_cuda_peak_stats()
    load_started_at = time.perf_counter()
    tokenizer, model = _load_local_chat_model(
        MODEL_NAME,
        dtype=DTYPE,
        device=DEVICE,
        load_in_4bit=LOAD_IN_4BIT,
        bnb_4bit_quant_type=BNB_4BIT_QUANT_TYPE,
        bnb_4bit_use_double_quant=BNB_4BIT_USE_DOUBLE_QUANT,
    )
    _maybe_cuda_sync()
    load_elapsed_seconds = time.perf_counter() - load_started_at
    load_metrics = {
        "model_name": MODEL_NAME,
        "load_elapsed_seconds": _format_seconds(load_elapsed_seconds),
        "device": DEVICE,
        "dtype": DTYPE,
        "load_in_4bit": LOAD_IN_4BIT,
        "enable_thinking": ENABLE_THINKING,
        "gpu_after_load": _gpu_snapshot(),
    }

    results = []
    markdown_parts = []
    query_metrics = []
    for query in QUERIES:
        system_prompt, user_prompt = _query_rewrite_prompt(query, creator_names, BASE_NOW)
        raw_response, metrics = _run_local_chat(
            tokenizer,
            model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_new_tokens=MAX_NEW_TOKENS,
            temperature=TEMPERATURE,
            do_sample=DO_SAMPLE,
            enable_thinking=ENABLE_THINKING,
        )
        parse_error = None
        try:
            parsed = _extract_json_block(raw_response)
        except Exception as exc:  # noqa: BLE001
            parsed = {}
            parse_error = str(exc)
        row = {
            "query": query,
            "model_name": MODEL_NAME,
            "base_now": BASE_NOW,
            "parsed": parsed,
            "raw_response": raw_response,
            "parse_error": parse_error,
            "creator_in_known_list": bool(parsed) and parsed.get("creator") in creator_names,
            "metrics": metrics,
        }
        results.append(row)
        query_metrics.append({"query": query, **metrics})
        markdown_parts.append(_markdown_result(query, parsed, raw_response))

    summary_lines = [
        "这个脚本只看本地小模型能不能把 query 转成结构化检索意图。",
        "重点看作者、时间范围、keywords、expanded_keywords、search_text 是否像样。",
        "如果 expanded_keywords 很乱，说明它不适合直接负责词扩写。",
        "如果时间范围经常空或错，时间解析仍应由 rule parser 负责。",
        f"模型加载耗时: {load_metrics['load_elapsed_seconds']}s",
    ]
    write_json(output_dir / "results.json", results)
    write_json(
        output_dir / "metrics.json",
        {
            "load_metrics": load_metrics,
            "query_metrics": query_metrics,
        },
    )
    write_text(
        output_dir / "README.md",
        "# local_llm_query_rewrite_demo\n\n## 你该怎么看结果\n"
        + "\n".join(f"- {line}" for line in summary_lines)
        + "\n\n"
        + _markdown_metrics(load_metrics, query_metrics)
        + "\n"
        + "\n\n".join(markdown_parts)
        + "\n",
    )
    print_brief(
        "local_llm_query_rewrite_demo",
        [
            f"results: {output_dir / 'results.json'}",
            f"metrics: {output_dir / 'metrics.json'}",
            *summary_lines,
        ],
    )


if __name__ == "__main__":
    safe_main(
        "local_llm_query_rewrite_demo",
        OUTPUT_DIR,
        main,
        auto_install=True,
        install_requirements_file="requirements-experiments.txt",
        install_packages=[
            "git+https://github.com/huggingface/transformers.git",
            "accelerate>=1.0.0",
            "bitsandbytes>=0.46.1",
        ],
    )
