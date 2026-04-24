from __future__ import annotations

from typing import Any


SOURCE_TYPE_DESCRIPTIONS = {
    "bilibili_video": "Bilibili 普通视频。",
    "xiaohongshu_live_replay": "小红书直播回放。",
    "tencent_meeting_recording": "腾讯会议录制，通常是周会或会议回放。",
    "zsxq_pdf_document": "知识星球里的 PDF 文档或周报。",
    "zsxq_talk": "知识星球里的长文 talk。",
    "pdf_document": "本地 PDF 文档。",
    "text_document": "本地纯文本或笔记文档。",
}

FOCUS_TYPE_DESCRIPTIONS = {
    "overview": "问的是整体总结、主要讲了什么、这期内容概览。",
    "viewpoint": "问的是观点、判断、立场、看法。",
    "prediction": "问的是未来判断、预测、接下来会怎样。",
    "watch": "问的是关注点、跟踪点、观察信号。",
    "method": "问的是分析方法、框架、流程。",
    "knowledge": "问的是原理、机制、知识点。",
    "risk": "问的是风险、失效条件、不确定性。",
    "fact": "问的是事实、事件、发生了什么。",
}

MODE_DESCRIPTIONS = {
    "discover_recent": "面向'最近/最新/新发'这类内容发现问题，通常是找近期的新内容。",
    "item_summary": "用户想锁定一条或少量条目，并总结其内容。",
    "series_slice_summary": "用户想看某个系列在某段时间内的几条内容，并逐条或分批概览。",
    "topic_summary": "用户围绕某个主题检索相关内容，再做主题级总结。",
}


def parser_system_prompt() -> str:
    return (
        "你负责把自然语言知识库问题解析成 CanonicalQuery JSON。"
        "只输出一个 JSON 对象，不要输出 markdown，不要输出解释。"
        "creators、organizations、series、source_types、focus_types 必须从提供的候选集中选择。"
        "topics 可以是自由生成的简短主题词。"
        "如果没有足够把握，字段应留空数组或 null，而不是猜测。"
    )


def render_catalog_for_prompt(catalog_payload: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("候选 creators：")
    creators = catalog_payload.get("creators_catalog") or []
    if creators:
        for entry in creators:
            display_name = str(entry.get("display_name") or "").strip()
            aliases = _join(entry.get("aliases"))
            source_types = _join(entry.get("source_types"))
            organization_name = str(entry.get("organization_name") or "").strip()
            parts = [display_name]
            if aliases:
                parts.append(f"aliases={aliases}")
            if source_types:
                parts.append(f"source_types={source_types}")
            if organization_name:
                parts.append(f"organization={organization_name}")
            lines.append(f"- {' | '.join(parts)}")
    else:
        lines.append("- (empty)")

    lines.append("")
    lines.append("候选 organizations：")
    organizations = catalog_payload.get("organization_catalog") or []
    if organizations:
        for value in organizations:
            lines.append(f"- {value}")
    else:
        lines.append("- (empty)")

    lines.append("")
    lines.append("候选 series：")
    series_entries = catalog_payload.get("series_catalog") or []
    if series_entries:
        for entry in series_entries:
            series_id = str(entry.get("id") or "").strip()
            name = str(entry.get("name") or "").strip()
            creators = _join(entry.get("creators"))
            source_types = _join(entry.get("source_types"))
            organization_name = str(entry.get("organization_name") or "").strip()
            description = str(entry.get("description") or "").strip()
            parts = [f"id={series_id}", f"name={name}"]
            if creators:
                parts.append(f"creators={creators}")
            if source_types:
                parts.append(f"source_types={source_types}")
            if organization_name:
                parts.append(f"organization={organization_name}")
            if description:
                parts.append(f"description={description}")
            lines.append(f"- {' | '.join(parts)}")
    else:
        lines.append("- (empty)")

    lines.append("")
    lines.append("候选 source_types：")
    for value in catalog_payload.get("source_type_catalog") or []:
        desc = SOURCE_TYPE_DESCRIPTIONS.get(str(value), "")
        if desc:
            lines.append(f"- {value}: {desc}")
        else:
            lines.append(f"- {value}")

    lines.append("")
    lines.append("候选 focus_types：")
    for value in catalog_payload.get("focus_type_catalog") or []:
        desc = FOCUS_TYPE_DESCRIPTIONS.get(str(value), "")
        if desc:
            lines.append(f"- {value}: {desc}")
        else:
            lines.append(f"- {value}")
    return "\n".join(lines)


def one_shot_parser_prompt(*, query: str, catalog_payload: dict[str, Any]) -> str:
    mode_lines = "\n".join(f"- {name}: {desc}" for name, desc in MODE_DESCRIPTIONS.items())
    return (
        "任务：把用户问题解析成 CanonicalQuery JSON。\n\n"
        "字段说明：\n"
        "- mode: 选择最合适的问题模式。\n"
        f"{mode_lines}\n"
        "- creators: 从候选 creators 中选择零个或多个目标。creator 来自作品自身的作者元数据；如果 query 明显指向某人，或者指向与其强绑定的组织/系列，就可以填写。\n"
        "- organizations: 从候选 organizations 中选择零个或多个目标。organization 不是 creator alias；只有用户明显问组织或机构时才填写。\n"
        "- time_range: 如果 query 明确提到了 最近/昨天/上周/本周/本月/最新一期 等相对时间，优先填写 preset；不要擅自展开成具体日期。\n"
        "- source_types: 只有在 query 对平台或内容形态有明显限定时才填写，否则留空。\n"
        "- series: 填写候选 series 的 id，不填写 name。只有在 query 明显指向某个系列，或 query 的描述与系列 description 高度吻合时才填写。series 是用户定义或稳定归纳出的系列，不是开放关键词。\n"
        "- topics: 提取少量可能相关的主题词；可以适当泛化一层。例如“过去半年A关于大豆的观点是什么”可以写成 大豆、农产品、农业。不要把整句 query 直接抄进去。\n"
        "- focus_types: 这是弱字段。它对应 Normalize V2 topic card 的 Types。只有在置信度较高、或者用户意图非常明显时才填写；否则返回空数组，避免召回过少。比如“有哪些投资机会”可偏向 prediction/risk；“简单说说过去一个月有哪些关键信息”可偏向 overview；“PBROE 的投资原理是怎么说的”可偏向 method/knowledge。\n"
        "- sort: 用排序表达式数组表示排序意图。一般“最近/最新/新发”优先 published_at desc；普通主题检索优先 relevance desc，再辅以 published_at desc。\n"
        "- limit_items: 只有在 query 明显要求最新一期、某一条、少数几条时才填写；否则设为 null。\n\n"
        "重要约束：\n"
        "- creators、organizations、series、source_types、focus_types 只能从候选集中选择。\n"
        "- 不要发明新的 creator、organization、series、source_type 或 focus_type。\n"
        "- topics 可以自由生成，但应尽量短。\n"
        "- 如果没有足够把握，宁可留空，也不要强行填写。\n\n"
        f"{render_catalog_for_prompt(catalog_payload)}\n\n"
        f"用户问题：\n{query}\n\n"
        "只输出一个合法的 CanonicalQuery JSON 对象。"
    )


def _join(value: Any) -> str:
    if not isinstance(value, list):
        return ""
    parts = [str(item or "").strip() for item in value]
    parts = [item for item in parts if item]
    return ", ".join(parts)
