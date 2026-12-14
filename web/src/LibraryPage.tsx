import { useMemo, useState } from "react";
import type { ItemDetail, ItemSummary } from "./types";
import { Badge, EmptyState } from "./controls";
import { ItemDetailView } from "./NoteView";
import { safeSourceLink, formatDate } from "./formatting";

export function LibraryPage(props: {
  items: ItemSummary[];
  error: string;
  refreshItems: () => void;
  selectedItemId: string | null;
  setSelectedItemId: (itemId: string | null) => void;
  selectedItem: ItemDetail | null;
  selectedCardIndex: number | null;
  onDeleteItem: (itemId: string) => void;
  onResumeItem: (itemId: string) => void;
}) {
  const [itemSearch, setItemSearch] = useState("");
  const [sourceFilter, setSourceFilter] = useState("all");
  const [creatorFilter, setCreatorFilter] = useState("all");
  const sourceTypes = useMemo(() => {
    const labels = new Map<string, string>();
    for (const item of props.items) labels.set(item.source_type, item.source_type_label || item.source_type);
    return Array.from(labels.entries()).sort((a, b) => a[1].localeCompare(b[1], "zh-CN"));
  }, [props.items]);
  const creatorsForSource = useMemo(() => {
    const values = props.items
      .filter((item) => sourceFilter === "all" || item.source_type === sourceFilter)
      .map((item) => item.creator)
      .filter(Boolean);
    return Array.from(new Set(values)).sort((a, b) => a.localeCompare(b, "zh-CN"));
  }, [props.items, sourceFilter]);
  const filteredItems = useMemo(() => {
    const text = itemSearch.trim().toLowerCase();
    return props.items.filter((item) => {
      if (sourceFilter !== "all" && item.source_type !== sourceFilter) return false;
      if (creatorFilter !== "all" && item.creator !== creatorFilter) return false;
      if (!text) return true;
      return [item.title, item.creator, item.item_id, item.source_type, item.doc_summary]
        .join(" ")
        .toLowerCase()
        .includes(text);
    });
  }, [props.items, itemSearch, sourceFilter, creatorFilter]);

  if (props.selectedItemId) {
    return (
      <section className="library-detail-workspace">
        <section className="panel detail-panel library-detail-page">
          <div className="panel-title">
            <button className="ghost" onClick={() => props.setSelectedItemId(null)}>← 返回 Library</button>
            <span className="panel-actions">
              {props.selectedItem && safeSourceLink(props.selectedItem.item) && (
                <a className="source-link" href={props.selectedItem.item.source_url} target="_blank">Open source</a>
              )}
              {props.selectedItem?.item.can_resume && (
                <button className="secondary" onClick={() => props.onResumeItem(props.selectedItemId || "")}>继续处理</button>
              )}
              <button className="danger" onClick={() => props.onDeleteItem(props.selectedItemId || "")}>删除</button>
            </span>
          </div>
          {props.selectedItem ? (
            <ItemDetailView detail={props.selectedItem} selectedCardIndex={props.selectedCardIndex} />
          ) : (
            <EmptyState text="正在加载 normalized note..." />
          )}
        </section>
      </section>
    );
  }

  return (
    <section className="library-index-workspace">
      <section className="panel library-list library-list-full">
        <div className="panel-title">
          <span>Library</span>
          <button className="ghost" onClick={props.refreshItems}>Refresh</button>
        </div>
        <div className="library-filters">
          <input className="input" placeholder="搜索标题、作者、item id" value={itemSearch} onChange={(event) => setItemSearch(event.target.value)} />
          <select className="input" value={sourceFilter} onChange={(event) => setSourceFilter(event.target.value)}>
            <option value="all">全部来源</option>
            {sourceTypes.map(([source, label]) => <option key={source} value={source}>{label}</option>)}
          </select>
          <select className="input" value={creatorFilter} onChange={(event) => setCreatorFilter(event.target.value)}>
            <option value="all">全部作者</option>
            {creatorsForSource.map((creator) => <option key={creator} value={creator}>{creator}</option>)}
          </select>
        </div>
        {props.error && <div className="error">{props.error}</div>}
        <div className="library-table">
          {filteredItems.map((item) => (
            <div
              key={item.item_id}
              className={`library-row ${props.selectedItemId === item.item_id ? "active" : ""}`}
              onClick={() => props.setSelectedItemId(item.item_id)}
            >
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
                      props.onResumeItem(item.item_id);
                    }}
                  >
                    继续
                  </button>
                )}
                <button
                  className="danger"
                  onClick={(event) => {
                    event.stopPropagation();
                    props.onDeleteItem(item.item_id);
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
