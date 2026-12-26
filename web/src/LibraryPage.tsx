import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { ItemDetail, ItemSummary, LibraryQuery, LibraryResult } from "./types";
import { Badge, type ConfirmRequest, EmptyState } from "./controls";
import { ItemDetailView } from "./NoteView";
import { safeSourceLink, formatDate } from "./formatting";
import { parseTextLocation, textLocationHash, textScopeLabels } from "./FullText";
import { FullTextReader } from "./FullTextReader";
import { FullTextResults } from "./FullTextResults";
import "./FullText.css";

const healthFilters = [["all", "全部"], ["ok", "正常"], ["warn", "待处理"], ["error", "失败"]] as const;
const searchScopes = [["meta", "资料"], ["note", textScopeLabels.note], ["source", textScopeLabels.source]] as const;
type SearchScope = typeof searchScopes[number][0];

export function LibraryPage({ confirmAction, hash }: {
  confirmAction: (options: Omit<ConfirmRequest, "resolve">) => Promise<boolean>;
  hash: string;
}) {
  const [search, setSearch] = useState("");
  const [scope, setScope] = useState<SearchScope>("meta");
  const [textOffset, setTextOffset] = useState(0);
  const [textRefreshIndex, setTextRefreshIndex] = useState(0);
  const [searchContext, setSearchContext] = useState<{ hash: string; query: string; label: string }>();
  const [query, setQuery] = useState<LibraryQuery>({ page: 1, page_size: 50 });
  const [data, setData] = useState<LibraryResult>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState<string>();
  const [detail, setDetail] = useState<ItemDetail>();
  const [submitting, setSubmitting] = useState("");
  const [submitted, setSubmitted] = useState<string[]>([]);
  const table = useRef<HTMLDivElement>(null);
  const citation = parseTextLocation(hash);
  const searchHit = searchContext?.hash === hash ? searchContext : undefined;
  const loadList = !citation || data !== undefined;

  useEffect(() => {
    if (scope !== "meta") return;
    const q = search.trim();
    if (q === (query.q || "")) return;
    const timer = window.setTimeout(() => setQuery(previous => ({ ...previous, q, page: 1 })), 220);
    return () => window.clearTimeout(timer);
  }, [scope, search, query.q]);

  useEffect(() => {
    if (!loadList) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api.items(query, controller.signal).then(response => {
      if (controller.signal.aborted) return;
      setData(response);
      table.current?.scrollTo(0, 0);
    }).catch(err => {
      if (!controller.signal.aborted) setError(String(err));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [loadList, query]);

  useEffect(() => {
    setDetail(undefined);
    setError("");
    if (!selectedId) return;
    const controller = new AbortController();
    api.item(selectedId, controller.signal).then(response => {
      if (!controller.signal.aborted) setDetail(response);
    }).catch(err => {
      if (!controller.signal.aborted) setError(String(err));
    });
    return () => controller.abort();
  }, [selectedId]);

  function refresh() {
    setQuery(previous => ({ ...previous }));
  }

  async function deleteItem(itemId: string) {
    if (!await confirmAction({
      title: "Delete item?",
      body: "这会删除本地 item、normalized note 和对应的本地检索卡片。",
      confirmLabel: "Delete",
      tone: "danger",
    })) return;
    try {
      await api.deleteItem(itemId);
      setSelectedId(undefined);
      refresh();
    } catch (err) {
      setError(String(err));
    }
  }

  async function resumeItem(item: ItemSummary) {
    const id = item.item_id;
    if (submitting || submitted.includes(id)) return;
    const stage = item.normalized_status === "succeeded" ? "index"
      : item.normalized_status === "failed" ? "normalize" : "extract";
    setSubmitting(id);
    setError("");
    try {
      await api.resumeItem(id, stage);
      setSubmitted(previous => [...previous, id]);
    } catch (err) {
      setError(String(err));
    } finally {
      setSubmitting("");
    }
  }

  function resumeButton(item: ItemSummary) {
    if (!item.can_resume) return null;
    const queued = submitted.includes(item.item_id);
    return (
      <button className="secondary compact" disabled={!!submitting || queued}
        title={item.health_reason || "继续处理"} onClick={event => {
          event.stopPropagation();
          resumeItem(item);
        }}>
        {queued ? "已提交" : submitting === item.item_id ? "提交中" : "继续"}
      </button>
    );
  }

  const progress = submitted.length > 0 && (
    <div role="status" className="library-progress">
      已提交 {submitted.length} 条任务，<a href="#add">查看 Pipeline Status →</a>
    </div>
  );

  function closeReader() {
    window.location.hash = "library";
  }

  const page = data?.page ?? 1;
  const lastPage = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  return (
    <>
      {citation && (
        <FullTextReader key={hash} citation={citation} query={searchHit?.query} label={searchHit?.label}
          sourceLabels={data?.source_labels} returnToDetail={citation.itemId === selectedId}
          onReturn={closeReader} onDetails={itemId => {
            setSelectedId(itemId);
            closeReader();
          }} />
      )}
      {selectedId && !citation && (
        <section className="library-detail-workspace">
          <section className="panel detail-panel library-detail-page">
            <div className="panel-title">
              <button className="ghost" onClick={() => setSelectedId(undefined)}>← 返回 Library</button>
              <span className="panel-actions">
                {detail && (
                  <a className="source-link" href={textLocationHash({ itemId: selectedId, scope: "source" })}>查看原文</a>
                )}
                {detail && safeSourceLink(detail.item) && (
                  <a className="source-link" href={detail.item.source_url} target="_blank">Open source</a>
                )}
                {detail && resumeButton(detail.item)}
                <button className="danger" onClick={() => deleteItem(selectedId)}>删除</button>
              </span>
            </div>
            {progress}
            {error && <div className="error">{error}</div>}
            {detail ? <ItemDetailView detail={detail} selectedCardIndex={null} />
              : !error && <EmptyState text="正在加载 normalized note..." />}
          </section>
        </section>
      )}
      <section className="library-index-workspace" hidden={!!(citation || selectedId)}>
        <section className="panel library-list library-list-full">
          <div className="panel-title">
            <span>Library {data && <small className="subtle">{data.total_items} items · {data.total_cards} cards</small>}</span>
            <button className="ghost" disabled={loading || !!submitting} onClick={() => {
              setSubmitted([]);
              refresh();
              if (scope !== "meta") setTextRefreshIndex(index => index + 1);
            }}>Refresh</button>
          </div>
          <div role="group" aria-label="搜索范围" className="segmented-control full-text-scopes">
            {searchScopes.map(([value, label]) => (
              <button type="button" key={value} aria-pressed={scope === value} onClick={() => {
                if (scope !== value) {
                  setScope(value);
                  setTextOffset(0);
                }
              }}>{label}</button>
            ))}
          </div>
          <div className="library-filters">
            <input type="search" className="input" aria-label={scope === "meta" ? "搜索 Library" : "搜索" + textScopeLabels[scope]}
              placeholder={scope === "meta" ? "搜索标题、作者、摘要、item id" : "搜索" + textScopeLabels[scope] + "，多个关键词用空格分隔"}
              value={search} onChange={event => {
                if (event.target.value.trim() !== search.trim()) setTextOffset(0);
                setSearch(event.target.value);
              }} />
            <select className="input" aria-label="来源" value={query.source || ""}
              onChange={event => {
                setTextOffset(0);
                setQuery({ ...query, page: 1, source: event.target.value, creator: "" });
              }}>
              <option value="">全部来源</option>
              {data?.source_types.map(source => <option key={source} value={source}>{data.source_labels[source]}</option>)}
            </select>
            <select className="input" aria-label="作者" value={query.creator || ""}
              onChange={event => {
                setTextOffset(0);
                setQuery({ ...query, page: 1, creator: event.target.value });
              }}>
              <option value="">全部作者</option>
              {data?.creators.map(creator => <option key={creator} value={creator}>{creator}</option>)}
            </select>
          </div>
          {scope === "meta" && <div className="library-toolbar">
            <div role="group" aria-label="处理状态" className="library-health">
              {healthFilters.map(([health, label]) => (
                <button key={health} aria-pressed={(query.health ?? "all") === health}
                  onClick={() => setQuery({ ...query, health, page: 1 })}>
                  {label} <span>{data?.counts[health] ?? "–"}</span>
                </button>
              ))}
            </div>
            <div className="library-pages">
              <span className="subtle" aria-live="polite">{loading ? "加载中…" : `${data?.total ?? 0} 条 · ${page} / ${lastPage}`}</span>
              <button className="ghost" disabled={loading || page <= 1} onClick={() => setQuery({ ...query, page: page - 1 })}>上一页</button>
              <button className="ghost" disabled={loading || page >= lastPage} onClick={() => setQuery({ ...query, page: page + 1 })}>下一页</button>
            </div>
          </div>}
          {progress}
          {error && <div className="error">{error}</div>}
          {scope === "meta" ? <div className="library-table" ref={table} aria-busy={loading}>
            {!error && !loading && !data?.items.length && <EmptyState text="没有符合条件的记录" />}
            {data?.items.map(item => (
              <div key={item.item_id} className="library-row" onClick={() => setSelectedId(item.item_id)}>
                <span>
                  <button className="library-open"><strong>{item.title}</strong></button>
                  <small>{item.item_id}</small>
                  {item.health_status === "error" && item.health_reason && (
                    <small className="library-failure" title={item.health_reason}>{item.health_reason}</small>
                  )}
                </span>
                <span>{item.creator || "unknown"}{item.creator_inferred ? " · 推断" : ""}</span>
                <span>{formatDate(item.published_at)}</span>
                <span className="badges">
                  <Badge>{item.source_type_label || item.source_type}</Badge>
                  <Badge tone={item.normalized_status === "succeeded" ? "good" : "warn"}>{item.topic_card_count} cards</Badge>
                  {item.health_status !== "ok" && (
                    <Badge tone={item.health_status === "error" ? "danger" : "warn"}>{item.health_label}</Badge>
                  )}
                </span>
                <span className="row-actions">
                  {resumeButton(item)}
                  <button
                    className="danger"
                    onClick={(event) => {
                      event.stopPropagation();
                      deleteItem(item.item_id);
                    }}
                  >
                    删除
                  </button>
                </span>
              </div>
            ))}
          </div> : (
            <FullTextResults query={search} scope={scope} creator={query.creator} source={query.source}
              sourceLabels={data?.source_labels} offset={textOffset} refreshIndex={textRefreshIndex} onPage={setTextOffset}
              onOpen={(href, hit, keyword) => setSearchContext({ hash: href, query: keyword, label: hit.location })} />
          )}
        </section>
      </section>
    </>
  );
}
