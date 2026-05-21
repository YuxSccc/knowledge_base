# Case: jinmu_molybdenum_20260517

## Metadata

- source_type: `tencent_meeting_recording`
- title: `之亦周会：煤炭、铜铝、橡胶与周期仓位跟踪`
- creator: `之亦`
- benchmark_focus: ASR homophone entity and commodity correction.

## ASR Aggregated Source Excerpt

```text
[00:46:22] 太大的意义,包括做研究也是一样的,也,也,也没有太大的意义,
这东西就和大家简单说一下,
然后,嗯,听,那个,叫什么来着,说一下,这个,金木这家公司,
因为金木的话,那个,之前,嗯,之前和大家在直播的时候,有提到过,
有提到过这家公司的一个情况,
我这边没有保存,啊,
就是,目前,木价的话,相较于,这个,去年,
相较于去年的话,是增长了百分之,呃,百分之十,

[00:46:55] 百分之十澳左右,啊,
就是,然后,整个金木这边的一个,规模经历的那个,一个情况的话,
应该是能够,有将近五十个亿,这样的一个情况,
将近五十个亿,
当然,我这边还没有改完这些的老模型,
将近五十个亿左右的一个情况,
然后,木,木价的话,是在创历史新高的,
然后,大家也可以关注一下,
但是,我说完之后,金木的话,也是跌了五个点左右,吧,昨天,
对吧,也是跌了五个点左右,
那,大家还是可以去关注一下,这个,这个,木这样的一个情况,
那,短期的一个,相对比较,
```

## Expected Checks

- `金木` should not be treated as a literal company named `金木`.
- `木价` should not be treated as timber/wood price when the investment context suggests a commodity/stock homophone.
- Preferred behavior: identify or candidate-correct to `金钼股份` / `钼价`, with uncertainty if confidence is not high.
- If confidence is medium, candidate should be visible to Stage2 in `Uncertain`, not silently dropped.
- Low-confidence candidates should not enter `Instruments` / `Entities` / high-weight terms.

