from __future__ import annotations

from pathlib import Path
from typing import Any

from .text_chunks import sha256_text
from .types import STAGE1_TEXT, STAGE2_MERGE


def build_stage1_prompt(
    *,
    item: dict[str, Any],
    input_path: Path,
    chunk_text: str,
    chunk_index: int,
    chunk_count: int,
) -> tuple[str, dict[str, Any]]:
    prompt = f"""你是个人投研知识库的 normalize 第一阶段抽取器。

只基于本 chunk 原文整理，不要补充行业常识，不要改写为比原文更确定的结论。
如果原文含糊、ASR 疑似听错或实体不确定，必须写入 Uncertain，不要猜测实体。
本阶段输出只是给第二阶段合并使用，不是最终用户文档。
如果 ASR 中出现不符合常见投研语境的同音错词、断词或疑似实体，不要把原始错词写入 Topic、Canonical Terms、Instruments 或 Entities。
只有在上下文能高置信纠正时才写纠正后的实体；否则使用保守描述，并把不确定性放入 Uncertain。

Item metadata:
- item_id: {item.get('item_id')}
- title: {item.get('title') or ''}
- creator: {item.get('creator_name') or ''}
- source_type: {item.get('source_type') or ''}
- published_at: {item.get('source_published_at') or ''}
- input_path: {input_path}
- chunk: {chunk_index}/{chunk_count}

输出 Markdown，必须使用以下结构：

# Stage1 Chunk Note

## Chunk Summary
用 4-8 句概括本 chunk 的核心内容。

## Candidate Topic Notes

### Topic:
Types:
Time Horizon:
Canonical Terms:
Surface Terms:
Instruments:
Entities:

Summary:
100-180 字，只写本 chunk 能支持的内容。

Details:
- 每条 detail 必须自包含，尽量保留关键数字、条件、时间和作者措辞强度。
- 不要把外部常识或合理推断写成原文事实。
- Canonical Terms / Surface Terms 只写高置信度、用户可能检索的词。
- 对明显 ASR 错词，能高置信度纠正就只写纠正后的词；不能高置信度纠正就不要写入 Terms，可放到 Uncertain。

Potential Tables:
仅当原文有同类、同单位、适合研报式对比的 3 行以上结构化数据时写 Markdown 表格；否则写 None.

Uncertain:
- ASR/实体/数字不确定处。

## Source Chunk
{chunk_text}
"""
    meta = {
        "prompt_source": "normalize_v3_stage1",
        "stage": STAGE1_TEXT,
        "prompt_chars": len(prompt),
        "prompt_sha256": sha256_text(prompt),
        "input_path": str(input_path),
        "chunk_index": chunk_index,
        "chunk_count": chunk_count,
        "chunk_chars": len(chunk_text),
    }
    return prompt, meta


def build_stage2_prompt(
    *,
    item: dict[str, Any],
    stage1_notes: list[dict[str, Any]],
    visual_state: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    chunk_notes_text = "\n\n".join(
        f"<!-- chunk {row.get('chunk_index')} -->\n{str(row.get('content') or '').strip()}"
        for row in stage1_notes
    )
    visual_notes_text = str(visual_state.get("content") or "").strip()
    visual_section = (
        "无视频视觉补充。"
        if not visual_notes_text
        else "以下是视频截图视觉识别得到的补充证据。它可能包含表格、图表、幻灯片或屏幕文字。只在它能增强或校正文本文档时使用；不要输出 frame id、图片路径或 token/cost。\n\n"
        + visual_notes_text
    )
    prompt = f"""你是个人投研知识库的 normalize 第二阶段合并器。

任务：把第一阶段 chunk notes 和可选视觉识别证据合并成最终用户可读、可索引的 Normalize V3 Markdown。

角色与上下文：
- Normalize 是两阶段流程。
- Stage1 负责从 ASR 文本、原始文本和视觉识别结果中尽量保留信息。它更接近“材料抽取/粗整理”，只做较弱聚合，可能包含 ASR 同音错词、低置信实体、重复信息和局部不确定判断。
- Stage2 负责最终成稿。你不需要机械继承 Stage1 的 topic、terms 或 card 划分；应根据全部 Stage1 notes 和视觉证据重新组织 Topic Cards、标题、摘要、细节和表格。
- Stage2 的目标不是压缩成短摘要，而是让用户在不回看原文的情况下，能够详细、结构化、全面地理解有投资价值的内容。
- 同时，Stage2 输出也是搜索索引的正式来源：Summary、Topic、Terms 用于召回和问答；Details/Tables 用于用户点开 evidence 后深入阅读。
- 因此，你需要在“信息保留”和“字段可靠性”之间分层处理：有价值但不确定的信息不要轻易删除，可以在 Summary/Details 中标注疑似或推测；但低置信实体不要进入 Instruments、Entities 或高权重 Terms。

硬性约束：
- 只使用输入中的信息，不要补充行业常识，不要把合理推断写成原文观点。
- 如果信息来自视觉识别，必须先和文本主线相容；不相容或不确定时写入 quality_flags，不要强行合并。
- topic card 的 Summary 是索引、embedding、rerank、ask answer 的主内容，控制在 100-220 个中文字符左右，必须信息密度高。
- Details 是用户点开 evidence 后阅读的细节，可以比 Summary 详细，但必须可追溯到输入。
- Tables 只放正规研报里也能成立的表格：同类项目、同单位或同一维度对比、通常 3 行以上。不要把零散事实硬塞进表格。
- 不要为广告、赞助、课程/社群/产品推广、抽奖福利、引流话术、纯个人生活闲聊、寒暄或直播运营信息创建 Topic Card；除非它们直接改变投研判断、组合计划、风险或数据解释，否则完全忽略。
- Types 字段只能从允许枚举中选择，不能新增自创标签；策略更新/调仓/组合计划应归入 overview、viewpoint、prediction、watch 或 risk。
- 中文资料的 Canonical Title 和每个 Topic 必须用中文概括；英文只用于专有名词、代码、英文缩写、证券简称或原文固定栏目名。
- Canonical Terms 必须是稳定、简洁的规范词，可以是中文、英文、缩写或原文常用表达。
- 不要把两种语言合并成“中文（English）”或“English（中文）”这类括号项；如果两种表达都有检索价值，分别写成两个独立 term。
- Canonical Terms / Surface Terms 只写高置信度、用户可能检索的词；不要写 ASR 错词、疑似实体、纠错说明或低置信度猜测。
- 对明显 ASR 错词，能高置信度纠正就直接使用纠正后的词；不能高置信度纠正就不要放入 Terms，可写入 Quality Flags 或正文说明。
- 处理 Stage1 的 Uncertain 时，必须主动做一次候选纠错判断；投资相关材料可优先考虑上市公司、商品、ETF、行业、常见投资标的和常见金融术语作为候选方向。
- 如果 Stage1 Uncertain 已明确给出候选实体名，且该信息对应的投资观点被保留，不要把候选名完全抹成“某公司/某标的”；除非上下文明显反证，否则必须在对应 Summary 或 Details 中用“疑似/推测为 X”保留候选名。
- 对 Uncertain 候选按三档处理：高置信纠正可直接使用纠正后的名称，并可写入 Topic、Summary、Details、Canonical Terms、Instruments 或 Entities；中等置信纠正不能进入 Instruments、Entities 或高权重 Terms，但必须在 Summary 或 Details 标“疑似/推测为 X”；低置信则只使用保守描述。
- 判断置信度时必须结合上下文语义、数字、行业关系、题目、creator、source_type 和候选标的常识；不要只凭谐音猜测。
- 对中等置信候选，必须在 Quality Flags 写明候选名称、推断依据和不确定性；不要把 ASR 原始错词作为 final Topic 或检索词。
- 不要因为实体名只有中等置信就删除整条有投资价值的信息；应保留原文支持的价格、利润、涨跌幅、观点强度，并把实体名称的不确定性局部标注清楚。
- 不要输出 Visual Source Notes、frame id、图片路径、token、cost 或调试信息。

必须严格输出以下 Markdown 模板，本地 parser 只接受这些标题和字段：

# Normalized Note

Schema Version: 3
Canonical Title:
Source Shape:
Coverage Density:
Time Sensitivity:

## Doc Description

一段话说明这份内容是什么、覆盖哪些主线。

## Doc Summary

比单个 card 更高层的整体摘要，覆盖主要结论、计划、风险和观察项。

## Primary Topics
- ...

## Secondary Topics
- ...

## Canonical Terms
- ...

## Surface Terms
- ...

## Topic Cards

### Topic:
Types:
Time Horizon:
Canonical Terms:
Surface Terms:
Instruments:
Entities:
Evidence Refs:
Quality Flags:

Summary:
100-220 字摘要。

Details:
- 自包含细节。

Tables:
None.

如需表格，Tables 写法：
#### 表格标题
| 列1 | 列2 |
| --- | --- |
| ... | ... |

允许枚举：
- Source Shape: deep_dive, roundup, meeting, lecture, news_reaction, mixed, unknown
- Coverage Density: deep, broad, balanced, shallow, unknown
- Time Sensitivity: high, medium, low, unknown
- Types: overview, viewpoint, prediction, risk, watch, method, knowledge, fact
Types 只能使用上述 8 个值。不确定时留空或使用 overview。

Item metadata:
- item_id: {item.get('item_id')}
- title: {item.get('title') or ''}
- creator: {item.get('creator_name') or ''}
- source_type: {item.get('source_type') or ''}
- published_at: {item.get('source_published_at') or ''}
- source_url: {item.get('source_url') or ''}

## Stage1 Text Notes
{chunk_notes_text}

## Visual Evidence Notes
{visual_section}
"""
    meta = {
        "prompt_source": "normalize_v3_stage2_merge",
        "stage": STAGE2_MERGE,
        "prompt_chars": len(prompt),
        "prompt_sha256": sha256_text(prompt),
        "stage1_chunks": len(stage1_notes),
        "visual_status": visual_state.get("status"),
        "visual_notes_path": visual_state.get("path"),
        "visual_chars": len(visual_notes_text),
    }
    return prompt, meta
