from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Any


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
    "xiaohongshu_live_replay": ["小红书", "xhs", "直播回放", "回放", "录像"],
    "tencent_meeting_recording": ["腾讯会议", "会议录制", "会议回放", "录制回放"],
    "pdf_document": ["pdf", "研报", "报告"],
    "markdown_document": ["markdown", "md"],
    "text_document": ["txt", "文本", "笔记"],
    "news": ["新闻", "快讯", "简讯"],
}

KIND_KEYWORDS = {
    "viewpoint": ["观点", "看法", "立场", "判断", "怎么看"],
    "theory": ["理论", "知识点", "原理", "机制", "方法", "教程", "讲解"],
    "prediction": ["预测", "接下来", "下一步", "会不会", "会怎样"],
    "action": ["建议", "操作", "配置", "仓位", "买入", "加仓", "减仓"],
    "watch": ["关注", "跟踪", "观察", "观测", "留意", "盯住"],
    "risk": ["风险", "失效", "不确定性"],
    "fact": ["热点", "新闻", "发生了什么", "事件", "消息"],
    "overview": ["主要在讲什么", "最近主要在讲什么", "最近讲什么", "概览", "总结"],
}

LOW_SIGNAL_TERMS = {
    "的",
    "了",
    "对",
    "和",
    "与",
    "跟",
    "关于",
    "观点",
    "看法",
    "立场",
    "判断",
    "内容",
    "主题",
    "主要",
    "最近",
    "总结",
    "概览",
    "相关",
    "哪些",
    "视频",
    "作者",
    "讲什么",
    "如何",
    "什么",
    "一下",
}

DEFAULT_FALLBACK_UNIT_TYPES = ["transcript_chunk", "document_chunk"]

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


@dataclass
class SearchRequest:
    creator: str | None = None
    published_at_gte: str | None = None
    published_at_lte: str | None = None
    source_types: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    search_text: str = ""
    limit: int = 10
    debug: dict[str, Any] = field(default_factory=dict)

    def with_default_time_window(self, *, base_now: datetime, months: int) -> "SearchRequest":
        if self.published_at_gte or self.published_at_lte:
            return self
        start = _shift_month(base_now, -months)
        return SearchRequest(
            creator=self.creator,
            published_at_gte=start.isoformat(),
            published_at_lte=base_now.isoformat(),
            source_types=list(self.source_types),
            kinds=list(self.kinds),
            keywords=list(self.keywords),
            search_text=self.search_text,
            limit=self.limit,
            debug={**self.debug, "default_time_window_months": months},
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_search_request_from_ask(
    query: str,
    *,
    creator_records: list[dict[str, Any]],
    base_now: datetime,
    limit: int = 10,
) -> SearchRequest:
    creator_matches = match_creators(query, creator_records)
    time_info = extract_time_range(query, base_now=base_now)
    source_types = extract_source_types(query)
    kinds = extract_kinds(query)
    search_text = clean_search_text(
        query,
        matched_creators=creator_matches,
        matched_time_phrases=time_info["matched_phrases"],
        source_types=source_types,
        kinds=kinds,
    )
    keywords = extract_keywords(search_text)
    if keywords:
        search_text = " ".join(keywords)
    return SearchRequest(
        creator=creator_matches[0]["display_name"] if creator_matches else None,
        published_at_gte=time_info.get("published_at_gte"),
        published_at_lte=time_info.get("published_at_lte"),
        source_types=source_types,
        kinds=kinds,
        keywords=keywords,
        search_text=search_text,
        limit=limit,
        debug={
            "creator_matches": creator_matches,
            "time_parse": time_info,
            "source_types": source_types,
            "kinds": kinds,
        },
    )


def extract_kinds(query: str) -> list[str]:
    kinds: list[str] = []
    for kind, keywords in KIND_KEYWORDS.items():
        if any(keyword in query for keyword in keywords):
            kinds.append(kind)
    return kinds


def extract_source_types(query: str) -> list[str]:
    lowered = query.lower()
    hits: list[str] = []
    for source_type, keywords in SOURCE_KEYWORDS.items():
        if any(keyword in lowered for keyword in keywords):
            hits.append(source_type)
    return hits


def normalize_for_match(value: str) -> str:
    return re.sub(r"[\W_]+", "", value).lower()


def match_creators(query: str, creator_records: list[dict[str, Any]], *, top_n: int = 5, score_cutoff: float = 60.0) -> list[dict[str, Any]]:
    normalized_query = normalize_for_match(query)
    exact_hits: list[dict[str, Any]] = []
    for creator in creator_records:
        name = str(creator["display_name"])
        for alias in _creator_aliases(creator):
            normalized_alias = normalize_for_match(alias)
            if normalized_alias and normalized_alias in normalized_query:
                exact_hits.append(
                    {
                        "display_name": name,
                        "creator_id": creator["creator_id"],
                        "score": 100.0 if alias == name else 96.0,
                        "reason": "exact_substring" if alias == name else "alias_substring",
                        "matched_text": alias,
                    }
                )
                break
    if exact_hits:
        return exact_hits[:top_n]

    try:
        from rapidfuzz import fuzz, process

        candidate_pairs: list[tuple[str, dict[str, Any]]] = []
        seen_aliases: set[str] = set()
        for creator in creator_records:
            for alias in _creator_aliases(creator):
                if alias in seen_aliases:
                    continue
                seen_aliases.add(alias)
                candidate_pairs.append((alias, creator))
        candidates = {alias: creator for alias, creator in candidate_pairs}
        matches = process.extract(
            query,
            list(candidates.keys()),
            scorer=fuzz.WRatio,
            limit=max(top_n * 3, 10),
            score_cutoff=score_cutoff,
        )
        deduped: list[dict[str, Any]] = []
        seen_creator_ids: set[str] = set()
        for alias, score, _ in matches:
            creator = candidates[alias]
            creator_id = str(creator["creator_id"])
            if creator_id in seen_creator_ids:
                continue
            seen_creator_ids.add(creator_id)
            deduped.append(
                {
                    "display_name": creator["display_name"],
                    "creator_id": creator_id,
                    "score": float(score),
                    "reason": "rapidfuzz",
                    "matched_text": alias,
                }
            )
            if len(deduped) >= top_n:
                break
        return deduped
    except ImportError:
        scored: list[dict[str, Any]] = []
        for creator in creator_records:
            best_score = 0.0
            best_alias = str(creator["display_name"])
            for alias in _creator_aliases(creator):
                score = SequenceMatcher(None, query, alias).ratio() * 100
                if score > best_score:
                    best_score = score
                    best_alias = alias
            if best_score >= score_cutoff:
                scored.append(
                    {
                        "display_name": creator["display_name"],
                        "creator_id": creator["creator_id"],
                        "score": round(best_score, 2),
                        "reason": "difflib",
                        "matched_text": best_alias,
                    }
                )
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:top_n]


def _creator_aliases(creator: dict[str, Any]) -> list[str]:
    display_name = str(creator.get("display_name") or "")
    source_native = creator.get("source_native") or {}
    aliases = [display_name]
    aliases.extend(str(alias or "").strip() for alias in source_native.get("aliases") or [])
    organization_name = str(source_native.get("organization_name") or "").strip()
    if organization_name:
        aliases.append(organization_name)
    aliases.extend(str(alias or "").strip() for alias in source_native.get("organization_aliases") or [])
    parts = [part.strip() for part in re.split(r"[_\\-\\s/|]+", display_name) if part.strip()]
    for part in parts:
        if len(part) >= 2:
            aliases.append(part)
    for part in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}", display_name):
        aliases.append(part)
    compact = display_name.replace("_", "")
    if compact != display_name:
        aliases.append(compact)
    deduped: list[str] = []
    for alias in aliases:
        if alias not in deduped:
            deduped.append(alias)
    return deduped


def extract_keywords(search_text: str) -> list[str]:
    phrases = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}", search_text)
    deduped: list[str] = []
    for phrase in phrases:
        phrase = _normalize_phrase(phrase)
        if phrase in LOW_SIGNAL_TERMS:
            continue
        if phrase not in deduped:
            deduped.append(phrase)
    return deduped[:8]


def _normalize_phrase(value: str) -> str:
    cleaned = value.strip()
    cleaned = re.sub(r"^(对|把|将|跟|与|和|有关|关于)+", "", cleaned)
    cleaned = re.sub(r"(的|了|呢|吗|吧)+$", "", cleaned)
    return cleaned.strip()


def clean_search_text(
    query: str,
    *,
    matched_creators: list[dict[str, Any]],
    matched_time_phrases: list[str],
    source_types: list[str],
    kinds: list[str],
) -> str:
    cleaned = query
    for creator in matched_creators:
        cleaned = cleaned.replace(creator["display_name"], " ")
        matched_text = creator.get("matched_text")
        if matched_text:
            cleaned = cleaned.replace(str(matched_text), " ")
        cleaned = cleaned.replace(creator["display_name"].replace("_", ""), " ")
    for phrase in matched_time_phrases:
        cleaned = cleaned.replace(phrase, " ")
    for shell in QUESTION_SHELLS:
        cleaned = cleaned.replace(shell, " ")
    for source_type in source_types:
        for keyword in SOURCE_KEYWORDS.get(source_type, []):
            cleaned = cleaned.replace(keyword, " ")
    for kind in kinds:
        for keyword in KIND_KEYWORDS.get(kind, []):
            cleaned = cleaned.replace(keyword, " ")
    for term in LOW_SIGNAL_TERMS:
        cleaned = cleaned.replace(term, " ")
    cleaned = re.sub(r"[？?，,。.!！；;：:]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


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


def _shift_month(dt: datetime, delta_months: int) -> datetime:
    month_index = dt.month - 1 + delta_months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _month_bounds(dt: datetime) -> tuple[datetime, datetime]:
    start = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = dt.replace(day=monthrange(dt.year, dt.month)[1], hour=23, minute=59, second=59, microsecond=0)
    return start, end


def extract_time_range(query: str, *, base_now: datetime) -> dict[str, Any]:
    matched_phrases: list[str] = []
    debug: dict[str, Any] = {}
    for pattern, handler in [
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)天", _days_handler),
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)周", _weeks_handler),
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)(个月|月)", _months_handler),
        (r"(最近|过去|近)([一二两三四五六七八九十\d]+)年", _years_handler),
    ]:
        match = re.search(pattern, query)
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

    fixed = _fixed_time_windows(query, base_now)
    if fixed:
        return fixed

    explicit = _explicit_date_range(query, base_now)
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
    return base_now - timedelta(days=n), base_now, {"kind": "days", "value": n}


def _weeks_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    return base_now - timedelta(days=7 * n), base_now, {"kind": "weeks", "value": n}


def _months_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    return _shift_month(base_now, -n), base_now, {"kind": "months", "value": n}


def _years_handler(match: re.Match[str], base_now: datetime) -> tuple[datetime, datetime, dict[str, Any]]:
    n = parse_int_token(match.group(2)) or 1
    return base_now.replace(year=base_now.year - n), base_now, {"kind": "years", "value": n}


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
