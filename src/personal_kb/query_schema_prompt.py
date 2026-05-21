from __future__ import annotations

from typing import Any


SOURCE_TYPE_DESCRIPTIONS = {
    "bilibili_video": "Bilibili 普通视频。",
    "youtube_video": "YouTube 普通视频。",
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
        "输出对象只能包含这些字段：mode, creators, organizations, time_range, source_types, series, primary_topics, secondary_topics, intent_terms, topics, focus_types, sort, limit_items。"
        "creators、organizations、series、source_types、focus_types 必须从提供的候选集中选择。"
        "primary_topics、secondary_topics、intent_terms、topics 可以是自由生成的简短主题词。"
        "如果没有足够把握，字段应留空数组或 null，而不是猜测。"
    )


def render_catalog_for_prompt(catalog_payload: dict[str, Any]) -> str:
    lines: list[str] = []
    runtime_context = catalog_payload.get("runtime_context") or {}
    if isinstance(runtime_context, dict):
        current_date = str(runtime_context.get("current_date") or "").strip()
        corpus_range = runtime_context.get("corpus_published_at_range") or {}
        if current_date or isinstance(corpus_range, dict):
            lines.append("时间上下文：")
            if current_date:
                lines.append(f"- current_date={current_date}")
            if isinstance(corpus_range, dict):
                gte = str(corpus_range.get("gte") or "").strip()
                lte = str(corpus_range.get("lte") or "").strip()
                if gte or lte:
                    lines.append(f"- corpus_published_at_range={gte or 'unknown'}..{lte or 'unknown'}")
            lines.append("")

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
        "- organizations: 从候选 organizations 中选择零个或多个目标。organization 不是 creator alias；只有用户明显问组织或机构时才填写。不要再把已填入 organizations 的名称放进 primary_topics。\n"
        "- 如果 query 同时问多个独立目标，例如“A 和 B 最近有什么新观点”，分别填写 creators/organizations 中对应目标，不要把它们理解成同一篇文档必须同时满足的属性。\n"
        "- time_range: 如果 query 明确提到了 最近/昨天/上周/本周/本月/最新一期 等相对时间，优先填写 preset；不要擅自展开成具体日期。\n"
        "  如果 query 提到“三月下旬、4月初、3月20日以后”这类缺少年份但带有月份/日期的时间，用 current_date 的年份解释；如果这样会落在语料发布时间范围之外，再保持 preset/custom 并留空具体日期。\n"
        "  “最近”默认只填 preset=recent，不要自己展开成具体日期；“最新一期”默认 preset=latest 且 limit_items=1。\n"
        "  如果 query 明确说“半个月内、15天内、过去15天、近两周、过去两周”，这不是模糊的最近；用 current_date 计算具体 gte/lte，preset=custom。\n"
        "- source_types: 只有在 query 对平台或内容形态有明显限定时才填写，否则留空。\n"
        "- series: 填写候选 series 的 id，不填写 name。只有在 query 明显指向某个系列，或 query 的描述与系列 description 高度吻合时才填写。series 是用户定义或稳定归纳出的系列，不是开放关键词。\n"
        "- primary_topics: 用户真正要问的核心对象，通常是资产、公司、人物、事件、理论或明确主题。必须尽量少，通常 1-2 个。例如“最近怎么看某家公司”填该公司名。已经进入 creators 或 organizations 的目标名不要重复放入 primary_topics。\n"
        "- secondary_topics: 辅助召回的上位概念、相关行业或语义扩展。可以适当泛化一层。例如“过去半年A关于大豆的观点是什么”可填 农产品、农业。\n"
        "- intent_terms: 问法意图词，不是检索实体。例如 观点、计划、总结、风险、投资机会、估值、复盘。不要把它们和 primary_topics 混在一起。\n"
        "- topics: 必须等于 primary_topics + secondary_topics + intent_terms 的去重合并，用于兼容旧流程。\n"
        "- focus_types: 这是弱字段。它对应 Normalize topic card 的 Types。只有在置信度较高、或者用户意图非常明显时才填写；否则返回空数组，避免召回过少。比如“有哪些投资机会”可偏向 prediction/risk；“简单说说过去一个月有哪些关键信息”可偏向 overview；“PBROE 的投资原理是怎么说的”可偏向 method/knowledge。\n"
        "- sort: 必须是对象数组，每个对象格式固定为 {\"field\":\"published_at|relevance\",\"order\":\"asc|desc\"}。不要输出 \"published_at desc\" 这种字符串。\n"
        "  只有当用户是在找某个已知 series/栏目/平台的“最新一期、最近几期、上周几场”时，才把 published_at desc 放在第一位。\n"
        "  如果用户问的是“关于某个主题/资产/事件的视频或观点”，即使出现“最近/新发”，也应先 relevance desc，再 published_at desc，避免只因时间新而召回弱相关内容。\n"
        "- limit_items: 只有在 query 明显要求最新一期、某一条、少数几条时才填写；否则设为 null。\n\n"
        "重要约束：\n"
        "- 顶层不要输出 discover_recent、item_summary、series_slice_summary、topic_summary 这类布尔字段；mode 已经表达模式。\n"
        "- time_range 必须是对象，格式为 {\"preset\": null, \"gte\": null, \"lte\": null}；不要输出 null。\n"
        "- creators、organizations、series、source_types、focus_types 只能从候选集中选择。\n"
        "- 不要发明新的 creator、organization、series、source_type 或 focus_type。\n"
        "- primary_topics、secondary_topics、intent_terms、topics 可以自由生成，但应尽量短。\n"
        "- 不要把“观点、看法、计划、总结、视频、内容”这类意图词放进 primary_topics。\n"
        "- “某人/某组织 最近/半个月内 有什么新观点/计划/内容”且没有具体资产或主题时，mode 优先用 discover_recent；primary_topics 和 secondary_topics 留空，只在 intent_terms 放观点/计划/内容等意图词。\n"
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
