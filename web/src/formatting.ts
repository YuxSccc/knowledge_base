import type { ItemSummary, TokenUsage } from "./types";

export function safeSourceLink(item: ItemSummary) {
  return item.source_url && !["tencent_meeting_recording", "xiaohongshu_live_replay"].includes(item.source_type);
}

export function formatDate(value: string) {
  if (!value) return "no date";
  return value.slice(0, 10);
}

export function formatDateTime(value: string) {
  if (!value) return "no time";
  return value.replace("T", " ").slice(0, 16);
}

export function formatNumber(value: unknown) {
  const number = Number(value || 0);
  return Number.isFinite(number) ? new Intl.NumberFormat("zh-CN").format(number) : "-";
}

export function sumUsages(usages: TokenUsage[]) {
  return usages.reduce<TokenUsage>(
    (total, usage) => ({
      prompt_tokens: Number(total.prompt_tokens || 0) + Number(usage.prompt_tokens || 0),
      completion_tokens: Number(total.completion_tokens || 0) + Number(usage.completion_tokens || 0),
      total_tokens: Number(total.total_tokens || 0) + Number(usage.total_tokens || 0),
    }),
    { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
  );
}
