# Case: jpm_english_language_20260521

## Metadata

- item_id: `item_953a6263b3818099`
- source_type: `pdf_document`
- title: `JPM | US Energy: Khamenei: HEU to Remain in Iran...`
- inferred_creator_expected: `Brendan Henrici`
- inferred_organization_expected: `J.P. Morgan Securities LLC`
- benchmark_focus: English source document language handling in Stage2.

## Source Excerpt

```text
JPM | US Energy: Khamenei: HEU to Remain in Iran, US/Iran "Narrowing Gap",
Bond Yields & Equities, NVDA/Anthropic to Boost AI Infra, IPPs Best Day in a Year

US Energy
Specialist Sales Commentary
21 May 2026

Brendan Henrici - Specialist Sales - US Energy
J.P. Morgan Securities LLC

Khamenei: HEU to Remain in Iran, US/Iran "Narrowing Gap" ...
Are bond yields becoming a problem for equities?
According to JPM equity strategy, the equity risk premium proxy declined to 2.2%,
or 90bp below the long-run average of 3.1%.

NVDA/Anthropic to Boost AI Infra, IPPs Best Day in a Year...
We Upgrade AEE to OW from N...
DVN Dominates Lease Sale...
Updated E&Ps @ Strip...
```

## Expected Checks

- Final Stage2 output can preserve English proper nouns, tickers, source labels and metric abbreviations such as `NVDA`, `AEE`, `DVN`, `FCF yield`, `EBITDA`.
- User-facing narrative fields should be mostly Chinese:
  - `Doc Description`
  - `Doc Summary`
  - `Topic`
  - `Summary`
  - `Details`
  - table titles
  - `Quality Flags`
- Failure mode to avoid: copying full English sentences into `Details`, such as `Crude draw was partially offset by...`.
- Failure mode to avoid: filling `Canonical Terms` / `Surface Terms` with long English phrases that are not useful search terms.
- High-confidence metadata inference should identify the author and organization if item metadata lacks them.
- Searchability should remain intact for key terms: `JPM`, `US Energy`, `Iran`, `HEU`, `NVDA`, `Anthropic`, `IPP`, `AEE`, `DVN`, `EIA`.

## Probe References

- More-English baseline probe: `data/tool_cache/manual_stage2_prompt_tests/item_953a6263b3818099_zh_language_20260522T213334/output.md`
- Stricter-language probe: `data/tool_cache/manual_stage2_prompt_tests/item_953a6263b3818099_zh_strict_20260522T215556/output.md`

## Regression Notes

- The stricter prompt should reduce English-heavy lines materially without translating fixed financial identifiers incorrectly.
- It is acceptable for `Canonical Terms` and `Surface Terms` to contain English terms when they are likely search keys.
