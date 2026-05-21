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

        self.assertIn("不要把原始错词写入 Topic、Canonical Terms、Instruments 或 Entities", stage1_prompt)
        self.assertIn("Stage2 负责最终成稿", stage2_prompt)
        self.assertIn("信息保留", stage2_prompt)
        self.assertIn("字段可靠性", stage2_prompt)
        self.assertIn("必须主动做一次候选纠错判断", stage2_prompt)
        self.assertIn("不要把候选名完全抹成", stage2_prompt)
        self.assertIn("中等置信纠正不能进入 Instruments、Entities 或高权重 Terms", stage2_prompt)
        self.assertIn("必须在 Quality Flags 写明候选名称", stage2_prompt)


if __name__ == "__main__":
    unittest.main()
