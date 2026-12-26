import { request } from "./api";
import { formatDate } from "./formatting";

export const textScopeLabels = { note: "笔记", source: "原文" } as const;
export const searchScopeLabels = { ...textScopeLabels, all: "笔记和原文" } as const;
export type TextScope = keyof typeof textScopeLabels;
export type SearchScope = keyof typeof searchScopeLabels;

export type TextLocation = {
  itemId: string;
  scope: TextScope;
  start?: number;
};

type TextMetadata = {
  item_id: string;
  title: string;
  creator: string;
  source_type: string;
  published_at: string;
  scope: TextScope;
};

export type TextHit = TextMetadata & {
  start: number;
  snippet: string;
  location: string;
};

export type TextSearchPage = {
  hits: TextHit[];
  total: number;
  limit: number;
  offset: number;
};

type TextPage = TextMetadata & {
  start: number;
  text: string;
  total: number;
  next_start: number | null;
};

export function detailHash(itemId: string) {
  return "#library?" + new URLSearchParams({ detail: itemId });
}

export function textLocationHash({ itemId, scope, start }: TextLocation, page: "library" | "search" = "library") {
  const params = new URLSearchParams({ item: itemId, scope });
  if (start !== undefined) params.set("start", String(start));
  return "#" + page + "?" + params;
}

export function parseTextLocation(hash: string): TextLocation | undefined {
  const params = new URLSearchParams(hash.split("?", 2)[1]);
  const itemId = params.get("item");
  const scope = params.get("scope");
  if (!itemId || (scope !== "note" && scope !== "source")) return;

  const position = params.get("start");
  if (!position || !/^\d+$/.test(position)) return { itemId, scope };
  const start = Number(position);
  return Number.isSafeInteger(start) ? { itemId, scope, start } : { itemId, scope };
}

export function attribution(metadata: TextMetadata, sourceLabels?: Record<string, string>, location?: string) {
  return [
    metadata.creator,
    sourceLabels?.[metadata.source_type] || metadata.source_type,
    metadata.published_at && formatDate(metadata.published_at),
    location,
  ].filter(Boolean).join(" · ");
}

export function searchText(params: URLSearchParams, signal: AbortSignal) {
  return request<TextSearchPage>("/api/kb/search?" + params, { signal });
}

export function readText(itemId: string, scope: TextScope, start: number, limit: number, signal: AbortSignal) {
  const params = new URLSearchParams({ scope, start: String(start), limit: String(limit) });
  return request<TextPage>("/api/kb/read/" + encodeURIComponent(itemId) + "?" + params, { signal });
}

export function keywordPattern(query: string) {
  const keywords = query.trim().split(/\s+/u).filter(Boolean).sort((left, right) => right.length - left.length);
  if (!keywords.length) return;
  const escaped = keywords.map(word => word.replace(/[.*+?^$\{\}()|[\]\\]/g, "\\$&"));
  return new RegExp(escaped.join("|"), "giu");
}
