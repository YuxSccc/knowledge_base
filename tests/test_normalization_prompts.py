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
        self.assertIn("Stage2 是最终成稿，不要机械继承 Stage1", stage2_prompt)
        self.assertIn("Stage1 的 Uncertain 不是垃圾信息", stage2_prompt)
        self.assertIn("不得进入 Instruments、Entities、Canonical Terms", stage2_prompt)
        self.assertIn("Types", stage2_prompt)
        self.assertIn("必须从允许枚举中选择", stage2_prompt)


if __name__ == "__main__":
    unittest.main()
