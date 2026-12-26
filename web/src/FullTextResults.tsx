import { useEffect, useState } from "react";
import type { MouseEvent, ReactNode } from "react";
import { EmptyState } from "./controls";
import { attribution, keywordPattern, searchText, textLocationHash, textScopeLabels } from "./FullText";
import type { TextHit, TextScope, TextSearchPage } from "./FullText";
import { formatNumber } from "./formatting";

const PAGE_SIZE = 20;

type Props = {
  query: string;
  scope: TextScope;
  creator?: string;
  source?: string;
  sourceLabels?: Record<string, string>;
  offset: number;
  refreshIndex: number;
  onPage: (offset: number) => void;
  onOpen: (hash: string, hit: TextHit, query: string) => void;
};

type SearchState = {
  key: string;
  data?: TextSearchPage;
  error?: string;
};

export function FullTextResults({
  query, scope, creator, source, sourceLabels, offset, refreshIndex, onPage, onOpen,
}: Props) {
  const [state, setState] = useState<SearchState>();
  const keyword = query.trim();
  const params = new URLSearchParams({ q: keyword, scope, limit: String(PAGE_SIZE), offset: String(offset) });
  if (creator) params.set("creator", creator);
  if (source) params.set("source", source);
  const paramString = params.toString();
  const key = paramString + "#" + refreshIndex;

  useEffect(() => {
    if (!keyword) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      searchText(new URLSearchParams(paramString), controller.signal)
        .then(data => {
          if (!controller.signal.aborted) setState({ key, data });
        }).catch(error => {
          if (!controller.signal.aborted) setState({ key, error: String(error) });
        });
    }, 220);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [key, keyword, paramString]);

  if (!keyword) return <EmptyState text={"输入关键词搜索" + textScopeLabels[scope]} />;
  if (state?.key !== key) {
    return <p role="status" className="full-text-status">
      {scope === "source" ? "正在搜索原文。首次搜索需读取本地原文，可能需要几十秒。" : "正在搜索笔记…"}
    </p>;
  }
  if (state.error) return <div role="alert" className="error">{state.error}</div>;
  if (!state.data?.total) return <EmptyState text={"没有匹配的" + textScopeLabels[scope]} />;

  const { hits, total, limit, offset: pageOffset } = state.data;
  const range = Math.floor(pageOffset / limit) + 1;
  const totalPages = Math.ceil(total / limit);
  const highlight = keywordPattern(keyword);
  return (
    <>
      <div className="library-toolbar">
        <div className="library-pages">
          <span className="subtle" aria-live="polite">{formatNumber(total)} 条 · {range} / {totalPages}</span>
          <button type="button" className="ghost" disabled={pageOffset === 0}
            onClick={() => onPage(Math.max(0, pageOffset - limit))}>上一页</button>
          <button type="button" className="ghost" disabled={pageOffset + limit >= total}
            onClick={() => onPage(pageOffset + limit)}>下一页</button>
        </div>
      </div>
      <ol className="full-text-hits" aria-label={textScopeLabels[scope] + "搜索结果"}>
        {hits.map(hit => {
          const hash = textLocationHash({ itemId: hit.item_id, scope: hit.scope, start: hit.start });
          return (
            <li className="full-text-hit" key={hash}>
              <a href={hash} onClick={event => {
                if (sameTabClick(event)) onOpen(hash, hit, keyword);
              }}>{hit.title}</a>
              <p className="full-text-attribution">{attribution(hit, sourceLabels, hit.location)}</p>
              <p className="full-text-snippet">{highlightSnippet(hit.snippet, highlight)}</p>
            </li>
          );
        })}
      </ol>
    </>
  );
}

function sameTabClick(event: MouseEvent<HTMLAnchorElement>) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
}

function highlightSnippet(text: string, pattern?: RegExp) {
  if (!pattern) return text;
  const parts: ReactNode[] = [];
  let index = 0;
  for (const match of text.matchAll(pattern)) {
    parts.push(text.slice(index, match.index));
    parts.push(<mark key={match.index}>{match[0]}</mark>);
    index = match.index + match[0].length;
  }
  parts.push(text.slice(index));
  return parts;
}
