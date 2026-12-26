import { useEffect, useRef, useState } from "react";
import { EmptyState } from "./controls";
import { attribution, detailHash, keywordPattern, readText, textScopeLabels } from "./FullText";
import type { TextLocation } from "./FullText";
import { formatNumber } from "./formatting";

const PAGE_SIZE = 8000;
const CONTEXT_BEFORE = 600;

type Props = {
  citation: TextLocation;
  query?: string;
  label?: string;
  sourceLabels?: Record<string, string>;
  returnTo: "详情" | "Library" | "搜索结果" | "Search";
  onReturn: () => void;
};

type ReadingState = {
  requestedStart: number;
  data?: Awaited<ReturnType<typeof readText>>;
  error?: string;
};

export function FullTextReader({
  citation, query, label, sourceLabels, returnTo, onReturn,
}: Props) {
  const { itemId, scope, start: anchor } = citation;
  const initialStart = Math.max(0, (anchor ?? 0) - CONTEXT_BEFORE);
  const [start, setStart] = useState(initialStart);
  const [reading, setReading] = useState<ReadingState>();
  const heading = useRef<HTMLHeadingElement>(null);
  const highlight = useRef<HTMLElement>(null);
  const data = reading?.requestedStart === start ? reading.data : undefined;
  const error = reading?.requestedStart === start ? reading.error : undefined;

  // Align earlier pages with the first reading position so paging never skips or repeats text.
  const firstPageSize = initialStart % PAGE_SIZE || PAGE_SIZE;
  const limit = start === 0 ? firstPageSize : PAGE_SIZE;

  useEffect(() => {
    const controller = new AbortController();
    readText(itemId, scope, start, limit, controller.signal)
      .then(response => {
        if (!controller.signal.aborted) setReading({ requestedStart: start, data: response });
      }).catch(error => {
        if (!controller.signal.aborted) setReading({ requestedStart: start, error: String(error) });
      });
    return () => controller.abort();
  }, [itemId, scope, start, limit]);

  useEffect(() => {
    if (!data) return;
    const target = highlight.current || heading.current;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: highlight.current ? "center" : "nearest" });
  }, [data]);

  const textLabel = textScopeLabels[scope];
  const marked = data && anchor !== undefined ? anchoredText(data.text, anchor - data.start, query) : undefined;
  const pageEnd = data?.next_start ?? data?.total ?? 0;
  const pastEnd = data && start > 0 && !data.text;
  return (
    <section className="library-detail-workspace">
      <section className="panel library-detail-page full-text-reader" aria-label={textLabel + "阅读"}>
        <div className="panel-title">
          <button type="button" className="ghost" onClick={onReturn}>
            ← 返回{returnTo === "Library" || returnTo === "Search" ? " " : ""}{returnTo}
          </button>
          {returnTo === "详情" ? <span>{textLabel}</span> : (
            <button type="button" className="ghost" onClick={() => { window.location.hash = detailHash(itemId); }}>资料详情</button>
          )}
        </div>
        {error && <div role="alert" className="error">{textLabel}加载失败。{error}</div>}
        {!data && !error && <p role="status" className="full-text-status">正在加载{textLabel}…</p>}
        {data && (
          <>
            <header className="full-text-header">
              <span className="full-text-kind">{textLabel}</span>
              <h2 tabIndex={-1} ref={heading}>{data.title}</h2>
              <p className="full-text-attribution">{attribution(data, sourceLabels, label)}</p>
            </header>
            {data.text ? (
              <div className="full-text-reading" tabIndex={0} role="region" aria-label={textLabel + "正文"}>
                <div>
                  {marked ? (
                    <>{marked.before}<mark ref={highlight} tabIndex={-1}>{marked.match}</mark>{marked.after}</>
                  ) : data.text}
                </div>
              </div>
            ) : <EmptyState text={pastEnd ? "引用位置超出当前文本的范围" : "暂无可显示的正文"} />}
            {!!data.total && (
              <div className="library-toolbar full-text-reader-toolbar">
                <span className="subtle" aria-live="polite">
                  {data.text ? "第 " + formatNumber(data.start + 1) + "–" + formatNumber(pageEnd) + " 字 · " : ""}
                  共 {formatNumber(data.total)} 字
                </span>
                <div className="library-pages">
                  {pastEnd ? <button type="button" className="ghost" onClick={() => setStart(0)}>阅读开头</button> : (
                    <>
                      <button type="button" className="ghost" disabled={data.start === 0}
                        onClick={() => setStart(Math.max(0, data.start - PAGE_SIZE))}>上一页</button>
                      <button type="button" className="ghost" disabled={data.next_start === null} onClick={() => {
                        if (data.next_start !== null) setStart(data.next_start);
                      }}>下一页</button>
                    </>
                  )}
                </div>
              </div>
            )}
          </>
        )}
      </section>
    </section>
  );
}

function anchoredText(text: string, position: number, query?: string) {
  // The API counts Unicode code points. JavaScript slices use UTF-16 indices.
  if (position < 0 || position >= text.length) return;
  const points = Array.from(text);
  if (position >= points.length) return;
  const before = points.slice(0, position).join("");
  const remaining = text.slice(before.length);
  const keyword = query ? keywordPattern(query)?.exec(remaining) : undefined;
  const lineBreak = remaining.indexOf("\n");
  const fragment = points.slice(position, position + 72).join("");
  const match = keyword?.index === 0 ? keyword[0] : lineBreak > 0 ? fragment.slice(0, lineBreak) : fragment;
  return { before, match, after: remaining.slice(match.length) };
}
