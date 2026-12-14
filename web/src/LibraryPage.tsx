import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { ItemDetail, LibraryQuery, LibraryResult } from "./types";
import { Badge, type ConfirmRequest, EmptyState } from "./controls";
import { ItemDetailView } from "./NoteView";
import { safeSourceLink, formatDate } from "./formatting";

export function LibraryPage({ confirmAction }: {
  confirmAction: (options: Omit<ConfirmRequest, "resolve">) => Promise<boolean>;
}) {
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState<LibraryQuery>({ page: 1, page_size: 50 });
  const [data, setData] = useState<LibraryResult>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState<string>();
  const [detail, setDetail] = useState<ItemDetail>();
  const table = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const q = search.trim();
    if (q === (query.q || "")) return;
    const timer = window.setTimeout(() => setQuery(previous => ({ ...previous, q, page: 1 })), 220);
    return () => window.clearTimeout(timer);
  }, [search, query.q]);

  useEffect(() => {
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
  }, [query]);

  useEffect(() => {
    setDetail(undefined);
    setError("");
    if (!selectedId) return;
    const controller = new AbortController();
    api.item(selectedId, controller.signal).then(setDetail).catch(err => {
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
      body: "这会删除本地 item、normalized note 和 ES 索引。",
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

  async function resumeItem(itemId: string) {
    try {
      const job = await api.resumeItem(itemId);
      window.alert(`已开始继续处理：${job.job_id.slice(0, 8)}。可在 Add 页面查看 Pipeline Status。`);
      refresh();
    } catch (err) {
      setError(String(err));
    }
  }

  if (selectedId) {
    return (
      <section className="library-detail-workspace">
        <section className="panel detail-panel library-detail-page">
          <div className="panel-title">
            <button className="ghost" onClick={() => setSelectedId(undefined)}>← 返回 Library</button>
            <span className="panel-actions">
              {detail && safeSourceLink(detail.item) && (
                <a className="source-link" href={detail.item.source_url} target="_blank">Open source</a>
              )}
              {detail?.item.can_resume && (
                <button className="secondary" onClick={() => resumeItem(selectedId)}>继续处理</button>
              )}
              <button className="danger" onClick={() => deleteItem(selectedId)}>删除</button>
            </span>
          </div>
          {error && <div className="error">{error}</div>}
          {detail ? <ItemDetailView detail={detail} selectedCardIndex={null} />
            : !error && <EmptyState text="正在加载 normalized note..." />}
        </section>
      </section>
    );
  }

  const page = data?.page ?? 1;
  const lastPage = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  return (
    <section className="library-index-workspace">
      <section className="panel library-list library-list-full">
        <div className="panel-title">
          <span>Library {data && <small className="subtle">{data.total_items} items · {data.total_cards} cards</small>}</span>
          <button className="ghost" disabled={loading} onClick={refresh}>Refresh</button>
        </div>
        <div className="library-filters">
          <input type="search" className="input" aria-label="搜索 Library" placeholder="搜索标题、作者、摘要、item id"
            value={search} onChange={event => setSearch(event.target.value)} />
          <select className="input" aria-label="来源" value={query.source || ""}
            onChange={event => setQuery({ ...query, page: 1, source: event.target.value, creator: "" })}>
            <option value="">全部来源</option>
            {data?.source_types.map(source => <option key={source} value={source}>{data.source_labels[source]}</option>)}
          </select>
          <select className="input" aria-label="作者" value={query.creator || ""}
            onChange={event => setQuery({ ...query, page: 1, creator: event.target.value })}>
            <option value="">全部作者</option>
            {data?.creators.map(creator => <option key={creator} value={creator}>{creator}</option>)}
          </select>
        </div>
        <div className="library-toolbar">
          <div className="library-pages">
            <span className="subtle" aria-live="polite">{loading ? "加载中…" : `${data?.total ?? 0} 条 · ${page} / ${lastPage}`}</span>
            <button className="ghost" disabled={loading || page <= 1} onClick={() => setQuery({ ...query, page: page - 1 })}>上一页</button>
            <button className="ghost" disabled={loading || page >= lastPage} onClick={() => setQuery({ ...query, page: page + 1 })}>下一页</button>
          </div>
        </div>
        {error && <div className="error">{error}</div>}
        <div className="library-table" ref={table} aria-busy={loading}>
          {!error && !loading && !data?.items.length && <EmptyState text="没有符合条件的记录" />}
          {data?.items.map(item => (
            <div key={item.item_id} className="library-row" onClick={() => setSelectedId(item.item_id)}>
              <span>
                <strong>{item.title}</strong>
                <small>{item.item_id}</small>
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
                {item.can_resume && (
                  <button
                    className="secondary compact"
                    title={item.health_reason || "继续处理"}
                    onClick={(event) => {
                      event.stopPropagation();
                      resumeItem(item.item_id);
                    }}
                  >
                    继续
                  </button>
                )}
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
        </div>
      </section>
    </section>
  );
}
