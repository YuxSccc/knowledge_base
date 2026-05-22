# Normalize Prompt Benchmarks

这个目录保存 Normalize prompt 迭代中暴露出的固定回归样本。

当前它不是自动评分框架，而是可提交的人工 benchmark：

- `cases/*.md` 保存 item metadata、ASR/OCR 聚合片段、关注点和期望行为。
- ASR 片段尽量保留原始错词、断句和口语，不做事后修正。
- 每次修改 Stage1 / Stage2 prompt 时，优先用这些 case 做离线对比，再决定是否合并。

## 评分口径

每个 case 至少关注：

- `coverage`: 是否保留了有投资价值的信息。
- `entity_resolution`: 是否正确处理 ASR 同音错词、模糊实体和候选名。
- `field_safety`: 低置信候选是否避免进入 `Canonical Terms` / `Instruments` / `Entities` 等高权重字段。
- `searchability`: 高置信、用户会搜索的对象是否进入 Topic / Summary / Terms。

## 当前 Case

- `cases/mingtai_live_20260521.md`: “明太”是否应识别或候选为明泰铝业。
- `cases/jinmu_molybdenum_20260517.md`: “金木/木价”是否应候选为金钼股份/钼价，而不是虚构“金木公司”。
- `cases/cimc_enric_ambiguous_20260521.md`: “中级/中集”在无历史上下文时不应误归为中铝国际；有作者历史上下文时应考虑中集安瑞科候选。
- `cases/jpm_english_language_20260521.md`: 英文研报输入下，用户可读叙述应中文化，英文只保留在必要专有名词和检索 term 中。
- `cases/weekly_meeting_language_regression_20260505.md`: 中文周会内容在强化中文输出约束后不应退化或丢失周期品种主线。
