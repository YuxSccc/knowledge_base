from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from calendar import monthrange
from dataclasses import asdict
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from _common import ParsedQuery, lexical_terms, parse_iso_datetime

logger = logging.getLogger("experiments.parsers")

QUESTION_SHELLS = [
    "帮我找",
    "帮我看看",
    "请问",
    "我想知道",
    "你能告诉我",
    "能不能帮我找",
    "有哪些",
    "是什么",
    "怎么看",
    "如何看待",
]

SOURCE_KEYWORDS = {
    "bilibili_video": ["b站", "bilibili", "视频", "up主", "up"],
    "pdf": ["pdf", "研报", "报告"],
    "news": ["新闻", "快讯", "简讯"],
}

INTENT_UNIT_TYPES = [
    (["观点", "看法", "立场", "判断", "怎么看"], ["thesis", "prediction", "item_overview"]),
    (["预测", "接下来", "下一步"], ["prediction", "thesis", "item_overview"]),
    (["风险", "失效", "不确定性"], ["risk", "thesis", "transcript_chunk"]),
    (["方法", "原理", "机制", "知识点", "教程"], ["knowledge_point", "method", "transcript_chunk"]),
    (["热点", "新闻", "发生了什么"], ["key_fact", "item_overview", "transcript_chunk"]),
]

_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def normalize_for_match(value: str) -> str:
    return re.sub(r"[\W_]+", "", value).lower()


def parse_int_token(token: str) -> int | None:
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if len(token) == 2 and token[0] == "十" and token[1] in _DIGITS:
        return 10 + _DIGITS[token[1]]
    if len(token) == 2 and token[1] == "十" and token[0] in _DIGITS:
        return _DIGITS[token[0]] * 10
    if len(token) == 3 and token[1] == "十" and token[0] in _DIGITS and token[2] in _DIGITS:
        return _DIGITS[token[0]] * 10 + _DIGITS[token[2]]
    if token in _DIGITS:
        return _DIGITS[token]
    return None


def _month_bounds(dt: datetime) -> tuple[datetime, datetime]:
    start = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = dt.replace(day=monthrange(dt.year, dt.month)[1], hour=23, minute=59, second=59, microsecond=0)
    return start, end


def _shift_month(dt: datetime, delta_months: int) -> datetime:
    month_index = dt.month - 1 + delta_months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def extract_time_range(query: str, *, base_now: datetime) -> dict[str, Any]:
    matched_phrases: list[str] = []
    debug: dict[str, Any] = {}
    text = query

    for pattern, handler in [
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)天", _days_handler),
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)周", _weeks_handler),
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)(个月|月)", _months_handler),
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)年", _years_handler),
    ]:
        match = re.search(pattern, text)
        if match:
            start, end, info = handler(match, base_now)
            matched_phrases.append(match.group(0))
            debug["relative_match"] = info
            return {
                "published_at_gte": start.isoformat(),
                "published_at_lte": end.isoformat(),
                "matched_phrases": matched_phrases,
                "debug": debug,
            }

    fixed = _fixed_time_windows(text, base_now)
    if fixed:
        matched_phrases.extend(fixed["matched_phrases"])
        return fixed

    explicit = _explicit_date_range(text, base_now)
    if explicit:
        return explicit

    return {
        "published_at_gte": None,
        "published_at_lte": None,
        "matched_phrases": matched_phrases,
        "debug": debug,
    }


def _days_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    end = base_now
    start = base_now - timedelta(days=n)
    return start, end, {"kind": "days", "value": n}


def _weeks_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    end = base_now
    start = base_now - timedelta(days=7 * n)
    return start, end, {"kind": "weeks", "value": n}


def _months_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    end = base_now
    start = _shift_month(base_now, -n)
    return start, end, {"kind": "months", "value": n}


def _years_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    end = base_now
    start = base_now.replace(year=base_now.year - n)
    return start, end, {"kind": "years", "value": n}


def _fixed_time_windows(text: str, base_now: datetime) -> dict[str, Any] | None:
    weekday = base_now.weekday()
    today_start = base_now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = base_now.replace(hour=23, minute=59, second=59, microsecond=0)
    mapping: list[tuple[str, tuple[datetime, datetime]]] = [
        ("今天", (today_start, today_end)),
        ("昨天", (today_start - timedelta(days=1), today_end - timedelta(days=1))),
        ("前天", (today_start - timedelta(days=2), today_end - timedelta(days=2))),
        ("本周", (today_start - timedelta(days=weekday), base_now)),
        ("这周", (today_start - timedelta(days=weekday), base_now)),
        ("上周", (today_start - timedelta(days=weekday + 7), today_end - timedelta(days=weekday + 1))),
        ("今年以来", (base_now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0), base_now)),
    ]
    month_start, month_end = _month_bounds(base_now)
    prev_month_start, prev_month_end = _month_bounds(_shift_month(base_now, -1))
    mapping.extend(
        [
            ("本月", (month_start, base_now)),
            ("这个月", (month_start, base_now)),
            ("上个月", (prev_month_start, prev_month_end)),
        ]
    )
    for phrase, (start, end) in mapping:
        if phrase in text:
            return {
                "published_at_gte": start.isoformat(),
                "published_at_lte": end.isoformat(),
                "matched_phrases": [phrase],
                "debug": {"fixed_window": phrase},
            }
    return None


def _explicit_date_range(text: str, base_now: datetime) -> dict[str, Any] | None:
    try:
        from dateparser import parse as date_parse
        from dateparser.search import search_dates
    except ImportError:
        return None

    range_match = re.search(
        r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?|\d{1,2}[-/月]\d{1,2}日?)\s*(到|至)\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?|\d{1,2}[-/月]\d{1,2}日?)",
        text,
    )
    if range_match:
        settings = {"RELATIVE_BASE": base_now, "PREFER_DATES_FROM": "past"}
        first = date_parse(range_match.group(1), languages=["zh"], settings=settings)
        second = date_parse(range_match.group(3), languages=["zh"], settings=settings)
        if first and second:
            start = first.replace(hour=0, minute=0, second=0, microsecond=0)
            end = second.replace(hour=23, minute=59, second=59, microsecond=0)
            return {
                "published_at_gte": start.isoformat(),
                "published_at_lte": end.isoformat(),
                "matched_phrases": [range_match.group(0)],
                "debug": {"explicit_range": range_match.group(0)},
            }

    dates = search_dates(text, languages=["zh"], settings={"RELATIVE_BASE": base_now, "PREFER_DATES_FROM": "past"}) or []
    if dates:
        phrase, parsed = dates[0]
        start = parsed.replace(hour=0, minute=0, second=0, microsecond=0)
        end = parsed.replace(hour=23, minute=59, second=59, microsecond=0)
        return {
            "published_at_gte": start.isoformat(),
            "published_at_lte": end.isoformat(),
            "matched_phrases": [phrase],
            "debug": {"explicit_date": phrase},
        }
    return None


def extract_source_types(query: str) -> list[str]:
    hits: list[str] = []
    lowered = query.lower()
    for source_type, keywords in SOURCE_KEYWORDS.items():
        if any(keyword in lowered for keyword in keywords):
            hits.append(source_type)
    return hits


def infer_preferred_unit_types(query: str) -> list[str]:
    preferred: list[str] = []
    for keywords, unit_types in INTENT_UNIT_TYPES:
        if any(keyword in query for keyword in keywords):
            for unit_type in unit_types:
                if unit_type not in preferred:
                    preferred.append(unit_type)
    if not preferred:
        preferred.extend(["item_overview", "transcript_chunk"])
    return preferred


def match_creators(query: str, creator_records: list[dict[str, Any]], *, top_n: int = 5, score_cutoff: float = 60.0) -> list[dict[str, Any]]:
    normalized_query = normalize_for_match(query)
    exact_hits: list[dict[str, Any]] = []
    for creator in creator_records:
        name = creator["display_name"]
        normalized_name = normalize_for_match(name)
        if normalized_name and normalized_name in normalized_query:
            exact_hits.append(
                {
                    "display_name": name,
                    "creator_id": creator["creator_id"],
                    "score": 100.0,
                    "reason": "exact_substring",
                    "matched_text": name,
                }
            )
            continue
        for alias in _creator_aliases(name):
            normalized_alias = normalize_for_match(alias)
            if normalized_alias and normalized_alias in normalized_query:
                exact_hits.append(
                    {
                        "display_name": name,
                        "creator_id": creator["creator_id"],
                        "score": 96.0,
                        "reason": "alias_substring",
                        "matched_text": alias,
                    }
                )
                break

    if exact_hits:
        return exact_hits[:top_n]

    try:
        from rapidfuzz import fuzz, process

        candidates = {creator["display_name"]: creator for creator in creator_records}
        matches = process.extract(
            query,
            list(candidates.keys()),
            scorer=fuzz.WRatio,
            limit=top_n,
            score_cutoff=score_cutoff,
        )
        return [
            {
                "display_name": name,
                "creator_id": candidates[name]["creator_id"],
                "score": float(score),
                "reason": "rapidfuzz",
                "matched_text": name,
            }
            for name, score, _ in matches
        ]
    except ImportError:
        scored: list[dict[str, Any]] = []
        for creator in creator_records:
            score = SequenceMatcher(None, query, creator["display_name"]).ratio() * 100
            if score >= score_cutoff:
                scored.append(
                    {
                        "display_name": creator["display_name"],
                        "creator_id": creator["creator_id"],
                        "score": round(score, 2),
                        "reason": "difflib",
                        "matched_text": creator["display_name"],
                    }
                )
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:top_n]


def _creator_aliases(display_name: str) -> list[str]:
    aliases = [display_name]
    parts = [part.strip() for part in re.split(r"[_\-\s/|]+", display_name) if part.strip()]
    for part in parts:
        if len(part) >= 2:
            aliases.append(part)
    for part in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}", display_name):
        aliases.append(part)
    compact = display_name.replace("_", "")
    if compact != display_name:
        aliases.append(compact)
    deduped: list[str] = []
    seen: set[str] = set()
    for alias in aliases:
        if alias not in seen:
            deduped.append(alias)
            seen.add(alias)
    return deduped


def _search_keywords(search_text: str) -> list[str]:
    phrases = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}", search_text)
    deduped: list[str] = []
    seen: set[str] = set()
    for phrase in phrases:
        if phrase not in seen:
            deduped.append(phrase)
            seen.add(phrase)
    return deduped[:8]


def clean_search_text(
    query: str,
    *,
    matched_creators: list[dict[str, Any]],
    matched_time_phrases: list[str],
    source_types: list[str],
) -> str:
    cleaned = query
    for creator in matched_creators:
        cleaned = cleaned.replace(creator["display_name"], " ")
        matched_text = creator.get("matched_text")
        if matched_text:
            cleaned = cleaned.replace(matched_text, " ")
        compact = creator["display_name"].replace("_", "")
        cleaned = cleaned.replace(compact, " ")
    for phrase in matched_time_phrases:
        cleaned = cleaned.replace(phrase, " ")
    for shell in QUESTION_SHELLS:
        cleaned = cleaned.replace(shell, " ")
    for source_type in source_types:
        for keyword in SOURCE_KEYWORDS.get(source_type, []):
            cleaned = cleaned.replace(keyword, " ")
    cleaned = re.sub(r"[？?，,。.!！]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def run_gliner_entities(text: str, *, model_name: str, labels: list[str], threshold: float) -> list[dict[str, Any]]:
    model = _load_gliner_model(model_name)
    entities = model.predict_entities(text, labels, threshold=threshold)
    normalized = []
    for entity in entities:
        normalized.append(
            {
                "text": entity["text"],
                "label": entity["label"],
                "score": round(float(entity["score"]), 4),
                "start": int(entity["start"]),
                "end": int(entity["end"]),
            }
        )
    return normalized


@lru_cache(maxsize=4)
def _load_gliner_model(model_name: str):
    from gliner import GLiNER

    return GLiNER.from_pretrained(model_name)


def parse_query_rule_based(
    query: str,
    *,
    creator_records: list[dict[str, Any]],
    base_now: datetime,
    use_gliner: bool = False,
    gliner_model_name: str = "urchade/gliner_small-v2.1",
    gliner_labels: list[str] | None = None,
    gliner_threshold: float = 0.35,
) -> ParsedQuery:
    creator_matches = match_creators(query, creator_records)
    time_info = extract_time_range(query, base_now=base_now)
    source_types = extract_source_types(query)
    search_text = clean_search_text(
        query,
        matched_creators=creator_matches,
        matched_time_phrases=time_info["matched_phrases"],
        source_types=source_types,
    )
    filters: dict[str, Any] = {}
    if creator_matches:
        filters["creator"] = creator_matches[0]["display_name"]
    if time_info.get("published_at_gte"):
        filters["published_at_gte"] = time_info["published_at_gte"]
        filters["published_at_lte"] = time_info["published_at_lte"]
    if source_types:
        filters["source_types"] = source_types
    if search_text:
        filters["keywords"] = _search_keywords(search_text)

    debug: dict[str, Any] = {
        "creator_matches": creator_matches,
        "time_parse": time_info,
        "source_types": source_types,
        "raw_terms": lexical_terms(query),
    }

    if use_gliner:
        if gliner_labels is None:
            gliner_labels = ["creator", "topic", "country", "commodity", "institution", "source_type"]
        try:
            entities = run_gliner_entities(
                query,
                model_name=gliner_model_name,
                labels=gliner_labels,
                threshold=gliner_threshold,
            )
            debug["gliner_entities"] = entities
            entity_hints = [entity["text"] for entity in entities if entity["label"] != "creator"]
            if entity_hints:
                filters["entity_hints"] = entity_hints[:8]
        except ImportError:
            debug["gliner_error"] = "GLiNER not installed"

    confidence = "low"
    if filters.get("creator") and filters.get("keywords"):
        confidence = "high"
    elif filters.get("creator") or filters.get("published_at_gte") or filters.get("keywords"):
        confidence = "medium"

    return ParsedQuery(
        raw_query=query,
        filters=filters,
        search_text=search_text,
        preferred_unit_types=infer_preferred_unit_types(query),
        fallback_unit_types=["item_overview", "transcript_chunk"],
        parser_confidence=confidence,
        debug=debug,
    )


def parse_query_with_small_llm(
    query: str,
    *,
    creator_records: list[dict[str, Any]],
    api_base: str,
    api_key: str,
    model_name: str,
    temperature: float = 0.0,
    timeout_seconds: int = 60,
) -> ParsedQuery:
    if not api_base or not model_name:
        return ParsedQuery(
            raw_query=query,
            filters={},
            search_text="",
            preferred_unit_types=[],
            fallback_unit_types=[],
            parser_confidence="low",
            debug={"error": "missing_api_base_or_model_name"},
        )

    creator_names = [creator["display_name"] for creator in creator_records]
    system_prompt = (
        "You convert a Chinese natural-language knowledge-base query into a compact JSON object. "
        "Do not answer the query. Only return JSON with keys: filters, search_text, "
        "preferred_unit_types, fallback_unit_types, parser_confidence, debug_notes. "
        "If a field is unknown, use empty object/list/string. "
        "filters may include creator, published_at_gte, published_at_lte, source_types, keywords, entity_hints."
    )
    user_prompt = (
        f"Known creators: {creator_names}\n"
        f"Query: {query}\n"
        "Return only JSON."
    )
    payload = {
        "model": model_name,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if "openrouter.ai" not in api_base:
        payload["response_format"] = {"type": "json_object"}

    request = urllib.request.Request(
        api_base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {api_key}"} if api_key else {}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return ParsedQuery(
            raw_query=query,
            filters={},
            search_text="",
            preferred_unit_types=[],
            fallback_unit_types=[],
            parser_confidence="low",
            debug={"error": f"http_{exc.code}", "body": body[:1000]},
        )
    except Exception as exc:  # noqa: BLE001
        return ParsedQuery(
            raw_query=query,
            filters={},
            search_text="",
            preferred_unit_types=[],
            fallback_unit_types=[],
            parser_confidence="low",
            debug={"error": str(exc)},
        )

    try:
        content = raw["choices"][0]["message"]["content"]
        parsed = _extract_json(content)
        return ParsedQuery(
            raw_query=query,
            filters=dict(parsed.get("filters") or {}),
            search_text=str(parsed.get("search_text") or ""),
            preferred_unit_types=list(parsed.get("preferred_unit_types") or []),
            fallback_unit_types=list(parsed.get("fallback_unit_types") or []),
            parser_confidence=str(parsed.get("parser_confidence") or "unknown"),
            debug={"debug_notes": parsed.get("debug_notes"), "raw_response": raw},
        )
    except Exception as exc:  # noqa: BLE001
        return ParsedQuery(
            raw_query=query,
            filters={},
            search_text="",
            preferred_unit_types=[],
            fallback_unit_types=[],
            parser_confidence="low",
            debug={"error": f"parse_failure: {exc}", "raw_response": raw},
        )


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found in response")
    return json.loads(cleaned[start : end + 1])


def parsed_query_markdown(result: ParsedQuery) -> str:
    lines = [f"# Query: {result.raw_query}", ""]
    lines.append("## ParsedQuery")
    lines.append("```json")
    lines.append(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    lines.append("```")
    lines.append("")
    lines.append("## 你该怎么看")
    lines.append(f"- parser_confidence: {result.parser_confidence}")
    lines.append(f"- search_text 是否干净: {result.search_text or '空'}")
    creator = result.filters.get("creator")
    if creator:
        lines.append(f"- 作者约束已识别: {creator}")
    else:
        lines.append("- 作者约束未识别")
    if result.filters.get("published_at_gte"):
        lines.append(
            f"- 时间范围已识别: {result.filters['published_at_gte']} -> {result.filters['published_at_lte']}"
        )
    else:
        lines.append("- 时间范围未识别")
    keywords = result.filters.get("keywords") or []
    lines.append(f"- 关键词候选: {keywords}")
    return "\n".join(lines).strip() + "\n"
