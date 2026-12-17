from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.normalization.prompts import build_stage1_prompt, build_stage2_prompt


class NormalizationPromptTests(unittest.TestCase):
    def test_single_pass_research_uses_full_editorial_rules_and_original_evidence(self) -> None:
        item = {"source_type": "pdf_document", "title": "某公司年报"}
        visual = {"content": "图中数字 123", "status": "cached"}
        direct, meta = build_stage2_prompt(item=item, source_text="本期报告原文", visual_state=visual)
        merge, merge_meta = build_stage2_prompt(
            item=item, stage1_notes=[{"chunk_index": 1, "content": "中间笔记"}], visual_state=visual
        )
        self.assertIn("## 完整原文\n本期报告原文", direct)
        self.assertIn("图中数字 123", direct)
        self.assertNotIn("Stage1", direct)
        self.assertNotIn("Stage2", direct)
        self.assertNotIn("<!-- chunk", direct)
        for rule in (
            "## 元数据推断规则", "## Topic Card 拆分规则", "## ASR 与不确定实体规则",
            "## 字段准入规则", "## Time Sensitivity 判断", "## Visual Evidence 使用规则",
            "## Tables 规则", "## Summary / Details 规则", "必须包含该 card 的核心对象、判断、关键数字或风险",
            "100-220 个中文字符", "不得进入 Instruments、Entities、Canonical Terms", "Inferred Creator:",
        ):
            self.assertIn(rule, direct)
            self.assertIn(rule, merge)
        self.assertEqual(
            direct.split("## 输出模板")[1].split("Item metadata:")[0],
            merge.split("## 输出模板")[1].split("Item metadata:")[0],
        )
        self.assertEqual((meta["normalize_mode"], meta["text_passes"], meta["stage1_chunks"]), ("research", 1, 0))
        self.assertEqual((merge_meta["text_passes"], merge_meta["stage1_chunks"]), (2, 1))
        self.assertIn("## Stage1 Text Notes", merge)

    def test_stage_prompts_reject_low_confidence_asr_entities_in_terms(self) -> None:
        item = {
            "item_id": "item_prompt",
            "title": "测试",
            "creator_name": "作者",
            "source_type": "tencent_meeting_recording",
            "source_published_at": "2026-05-21T00:00:00+08:00",
            "source_url": "https://example.com",
        }

        stage1_prompt, _ = build_stage1_prompt(
            item=item,
            input_path=Path("transcript.md"),
            chunk_text="ASR 文本",
            chunk_index=1,
            chunk_count=1,
        )
        stage2_prompt, _ = build_stage2_prompt(
            item=item,
            stage1_notes=[{"chunk_index": 1, "content": "Uncertain: ASR 疑似错词"}],
            visual_state={"status": "skipped_no_video", "content": ""},
        )

        self.assertIn("目标：", stage1_prompt)
        self.assertIn("从本 chunk 原文中抽取并保留足够完整的投研信息", stage1_prompt)
        self.assertIn("角色与上下文：", stage1_prompt)
        self.assertIn("Normalize 是两阶段流程", stage1_prompt)
        self.assertIn("Stage1 更接近“材料抽取/粗整理”", stage1_prompt)
        self.assertIn("不要把原始错词写入 Topic、Canonical Terms、Instruments 或 Entities", stage1_prompt)
        self.assertIn("## 核心目标", stage2_prompt)
        self.assertIn("## 处理顺序", stage2_prompt)
        self.assertIn("## 输出语言", stage2_prompt)
        self.assertIn("读者中文母语，基本不了解英文", stage2_prompt)
        self.assertNotIn("英文只有基本阅读能力", stage2_prompt)
        self.assertIn("面向用户阅读的叙述必须中文化", stage2_prompt)
        self.assertIn("不要整句照搬英文原文", stage2_prompt)
        self.assertIn("Stage2 是最终成稿，不要机械继承 Stage1", stage2_prompt)
        self.assertNotIn("## 元数据推断规则", stage2_prompt)
        self.assertNotIn("Inferred Creator", stage2_prompt)
        self.assertNotIn("Inferred Organizations", stage2_prompt)
        self.assertIn("Stage1 的 Uncertain 不是垃圾信息", stage2_prompt)
        self.assertIn("不得进入 Instruments、Entities、Canonical Terms", stage2_prompt)
        self.assertIn("Types", stage2_prompt)
        self.assertIn("必须从允许枚举中选择", stage2_prompt)

    def test_stage2_only_allows_metadata_inference_for_local_documents(self) -> None:
        local_item = {
            "item_id": "item_doc",
            "title": "报告.pdf",
            "creator_name": "",
            "source_type": "pdf_document",
            "source_published_at": "2026-05-21T00:00:00+08:00",
            "source_url": "",
            "source_native": {},
        }
        prompt, _ = build_stage2_prompt(
            item=local_item,
            stage1_notes=[{"chunk_index": 1, "content": "报告封面显示 J.P. Morgan。"}],
            visual_state={"status": "skipped_no_video", "content": ""},
        )
        self.assertIn("当前来源是本地文件类文档", prompt)
        self.assertIn("可以只在高置信时", prompt)
        self.assertIn("Inferred Creator", prompt)
        self.assertIn("Inferred Organizations", prompt)

        video_item = {**local_item, "source_type": "bilibili_video", "creator_name": "UP主"}
        prompt, _ = build_stage2_prompt(
            item=video_item,
            stage1_notes=[{"chunk_index": 1, "content": "内容"}],
            visual_state={"status": "skipped_no_video", "content": ""},
        )
        self.assertNotIn("元数据推断规则", prompt)
        self.assertNotIn("Inferred Creator", prompt)
        self.assertNotIn("Inferred Organizations", prompt)


if __name__ == "__main__":
    unittest.main()
