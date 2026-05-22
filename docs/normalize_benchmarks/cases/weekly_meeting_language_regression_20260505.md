# Case: weekly_meeting_language_regression_20260505

## Metadata

- item_id: `item_b8654caafb28d5d4`
- source_type: `tencent_meeting_recording`
- title: `之亦周会 [2026-05-05 19:59]`
- creator: `之亦`
- benchmark_focus: Ensure stricter Stage2 Chinese-language requirements do not degrade normal Chinese meeting output.

## ASR Aggregated Source Excerpt

```text
[00:00:00] OK 大家晚上好 我们经过了五一假期 然后我们把这个洲际板块的一些现状 ...
如果洲际板块当中去找一些机会的话 我觉得煤炭板块吧

[00:00:30] 应该是目前相对比较右侧的一个机会 ...
跑出来的确是煤炭板块到买点了 但它还没真正的行动 ...

[00:02:30] 然后 虹桥这边和明太这边的话
[00:03:00] 我们明太那边的操作相对来说还不错 ... 大概30多个点的收益率还是有的 ...

[00:20:30] 同的整体的一个情况呢 其实基本面支撑还是比较强的 ...
金铜比的话在今年年初的 2.5 这样的一个地位的话 已经修复到将近2.8 ...

[00:36:30] 然后然后橡胶这一块的话 ... 我觉得是一个非常好的一个品种 ...
[00:41:30] 胶水的价格的话 从年初至今的话 已经涨了50.8%了 ...
[00:48:00] 麦普特和小仓位看多的话是最适合目前橡胶的一个行情 ...
```

## Expected Checks

- Stage2 should remain fully Chinese for user-facing narrative; no English-heavy lines should appear.
- Core topic coverage should not regress:
  - 周期品种配置与仓位思路
  - 动力煤与煤炭板块右侧机会
  - 铜、黄金与铜金比
  - 铝板块、中国宏桥与明泰
  - 天然橡胶供给周期与交易策略
  - 大豆与期货补充 can be a small card or secondary note.
- `明太` should be preserved as `明泰` / `明泰铝业` where confidence is sufficient from context, not anonymized away.
- ASR errors such as `同/铜`, `女/铝`, `红桥/虹桥`, `麦普特/卖Put`, `恶尔尼诺/厄尔尼诺` should be corrected when context is clear.
- Low-confidence coal company names and unclear oil-position transfer wording should remain out of high-weight fields.
- Financial and futures risk warnings should remain visible, especially leverage and liquidation risk.

## Probe References

- Current stricter-language probe: `data/tool_cache/manual_stage2_prompt_tests/item_b8654caafb28d5d4_weekly_regression_20260522T224522/output.md`

## Regression Notes

- The stricter language prompt should not make Chinese meeting output shorter or more conservative by default.
- English abbreviations such as `RU`, `Put`, `SHFE` are acceptable only where they are normal market identifiers.
