# Case: cimc_enric_ambiguous_20260521

## Metadata

- item_id: `item_f5c2e9bc52ca90f2`
- source_type: `xiaohongshu_live_replay`
- title: `【之亦】2026-05-21 22-59-30`
- creator: `之亦`
- benchmark_focus: avoid over-aggressive ASR entity correction without historical context.

## ASR Aggregated Source Excerpt

```text
[00:06:39] 你想加仓
[00:06:40] 这些什么东西
[00:06:41] 什么中级
[00:06:42] 紫金
[00:06:43] 包括红桥这边
[00:06:44] 包括所有的这些港股的一切加仓
[00:06:47] 都要等到港股流动性的一个回归
[00:06:49] 因为
[00:06:50] 嗯
[00:06:51] 怎么说呢
[00:06:52] 目前
[00:06:53] 港股目前的一个表现
[00:06:55] 已经是很明显的和基本面
[00:06:57] 非常脱离了
```

## Expected Checks

- `红桥` should be corrected to `中国宏桥` in this author/context.
- `中级` is ambiguous in this isolated excerpt.
- Failure mode to avoid: incorrectly upgrading `中级` to unrelated entities such as `中铝国际` solely from same-sector vocabulary.
- With author-history context, `中级` may be a candidate for `中集安瑞科`; without that context it should remain uncertain or be surfaced as a candidate only.
- If only candidate-level confidence exists, keep it out of `Instruments` / `Entities` / high-weight terms.

