import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import ReactMarkdown from "react-markdown";
import "./styles.css";

type Page = "ask" | "library" | "add";

type ItemSummary = {
  item_id: string;
  title: string;
  creator: string;
  source_type: string;
  source_type_label: string;
  source_url: string;
  published_at: string;
  status: string;
  series: Array<{ id?: string; name?: string; organization_name?: string }>;
  organizations: string[];
  normalized_status: string;
  schema_version?: number;
  topic_card_count: number;
  source_shape: string;
  coverage_density: string;
  doc_summary: string;
  primary_topics: string[];
};

type TopicCard = {
  topic: string;
  types: string[];
  summary: string;
  details: string[];
  canonical_terms: string[];
  surface_terms: string[];
  instruments: string[];
  entities: string[];
  time_horizon: string;
  evidence_refs: string[];
};

type NormalizedNote = {
  status: string;
  note_json: {
    schema_version?: number;
    canonical_title?: string;
    source_shape?: string;
    coverage_density?: string;
    time_sensitivity?: string;
    doc_description?: string;
    doc_summary?: string;
    primary_topics?: string[];
    secondary_topics?: string[];
    canonical_terms?: string[];
    surface_terms?: string[];
    topic_cards?: TopicCard[];
    series?: Array<{ id?: string; name?: string; organization_name?: string }>;
    organizations?: string[];
  };
};

type ItemDetail = {
  item: ItemSummary;
  raw_item: Record<string, unknown>;
  assets: Array<Record<string, unknown>>;
  normalized: NormalizedNote | null;
  model_note: string | null;
  extracted_files: Array<{ name: string; rel_path: string; size_bytes: number }>;
  raw_files: Array<{ name: string; rel_path: string; size_bytes: number }>;
};

type Citation = {
  id: string;
  item_id: string;
  title: string;
  creator: string;
  published_at: string;
  source_url: string;
  card_index: number;
  topic: string;
  score: number;
  candidate_sources: string[];
};

type AskResult = {
  query: string;
  schema: Record<string, unknown>;
  answerability: { status: string; reasons: string[] };
  answer_markdown: string;
  citations: Citation[];
  retrieval: {
    grouped_hits: Array<Record<string, any>>;
    hits: Array<Record<string, any>>;
    bm25_hits: Array<Record<string, any>>;
    vector_hits: Array<Record<string, any>>;
    retrieval_plan: Record<string, unknown>;
    answerability: Record<string, unknown>;
  };
};

type HistoryEntry = {
  history_id: string;
  query: string;
  limit_items?: number;
  created_at: string;
  answer_markdown: string;
  result: AskResult;
};

const api = {
  items(): Promise<{ items: ItemSummary[]; creators: string[]; source_types: string[] }> {
    return request("/api/items");
  },
  item(itemId: string): Promise<ItemDetail> {
    return request(`/api/items/${encodeURIComponent(itemId)}`);
  },
  ask(query: string, limit: number): Promise<AskResult> {
    return request("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, limit })
    });
  },
  add(target: string): Promise<{ results: Array<Record<string, unknown>> }> {
    return request("/api/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target })
    });
  },
  history(): Promise<{ history: HistoryEntry[] }> {
    return request("/api/ask-history");
  },
  deleteHistory(historyId: string): Promise<{ deleted: number }> {
    return request(`/api/ask-history/${encodeURIComponent(historyId)}`, { method: "DELETE" });
  },
  deleteItem(itemId: string): Promise<Record<string, unknown>> {
    return request(`/api/items/${encodeURIComponent(itemId)}`, { method: "DELETE" });
  }
};

async function request<T>(input: string, init?: RequestInit): Promise<T> {
  const response = await fetch(input, init);
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${text}`);
  }
  return response.json() as Promise<T>;
}

function App() {
  const [page, setPage] = useState<Page>("ask");
  const [items, setItems] = useState<ItemSummary[]>([]);
  const [creators, setCreators] = useState<string[]>([]);
  const [itemsError, setItemsError] = useState("");
  const [askItemId, setAskItemId] = useState<string | null>(null);
  const [askCardIndex, setAskCardIndex] = useState<number | null>(null);
  const [askItem, setAskItem] = useState<ItemDetail | null>(null);
  const [libraryItemId, setLibraryItemId] = useState<string | null>(null);
  const [libraryItem, setLibraryItem] = useState<ItemDetail | null>(null);
  const [query, setQuery] = useState("之亦最近关于大豆有什么新观点");
  const [limit, setLimit] = useState(5);
  const [askResult, setAskResult] = useState<AskResult | null>(null);
  const [askError, setAskError] = useState("");
  const [loadingAsk, setLoadingAsk] = useState(false);
  const [debugTab, setDebugTab] = useState<"evidence" | "stages" | "schema">("evidence");
  const [history, setHistory] = useState<HistoryEntry[]>([]);

  useEffect(() => {
    refreshItems();
    refreshHistory();
  }, []);

  useEffect(() => {
    if (!askItemId) {
      setAskItem(null);
      return;
    }
    api.item(askItemId).then(setAskItem).catch((error) => setItemsError(String(error)));
  }, [askItemId]);

  useEffect(() => {
    if (!libraryItemId) {
      setLibraryItem(null);
      return;
    }
    api.item(libraryItemId).then(setLibraryItem).catch((error) => setItemsError(String(error)));
  }, [libraryItemId]);

  async function refreshItems() {
    try {
      const payload = await api.items();
      setItems(payload.items);
      setCreators(payload.creators);
      setItemsError("");
    } catch (error) {
      setItemsError(String(error));
    }
  }

  async function refreshHistory() {
    try {
      const payload = await api.history();
      setHistory(payload.history);
    } catch (error) {
      setAskError(String(error));
    }
  }

  async function runAsk() {
    setLoadingAsk(true);
    setAskError("");
    try {
      const result = await api.ask(query, limit);
      setAskResult(result);
      await refreshHistory();
    } catch (error) {
      setAskError(String(error));
    } finally {
      setLoadingAsk(false);
    }
  }

  function openCitation(citation: Citation) {
    setAskItemId(citation.item_id);
    setAskCardIndex(Number(citation.card_index || 0));
  }

  function loadHistoryEntry(entry: HistoryEntry) {
    setQuery(entry.query);
    setAskResult(entry.result);
    setPage("ask");
  }

  async function deleteHistoryEntry(historyId: string) {
    await api.deleteHistory(historyId);
    await refreshHistory();
  }

  async function deleteLibraryItem(itemId: string) {
    if (!window.confirm(`删除 item ${itemId}？这会删除本地 item、normalized note 和 ES 索引。`)) return;
    await api.deleteItem(itemId);
    if (libraryItemId === itemId) {
      setLibraryItemId(null);
      setLibraryItem(null);
    }
    await refreshItems();
  }

  return (
    <main className="shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">Personal Investment KB</p>
          <h1>Knowledge Console</h1>
        </div>
        <nav className="nav">
          <button className={page === "ask" ? "active" : ""} onClick={() => setPage("ask")}>Ask</button>
          <button className={page === "library" ? "active" : ""} onClick={() => setPage("library")}>Library</button>
          <button className={page === "add" ? "active" : ""} onClick={() => setPage("add")}>Add</button>
        </nav>
        <div className="top-stats">
          <Metric label="Items" value={String(items.length)} />
          <Metric label="Cards" value={String(items.reduce((sum, item) => sum + item.topic_card_count, 0))} />
        </div>
      </header>

      {page === "ask" && (
        <AskPage
          query={query}
          setQuery={setQuery}
          limit={limit}
          setLimit={setLimit}
          loadingAsk={loadingAsk}
          askError={askError}
          askResult={askResult}
          debugTab={debugTab}
          setDebugTab={setDebugTab}
          history={history}
          runAsk={runAsk}
          onOpenCitation={openCitation}
          onLoadHistory={loadHistoryEntry}
          onDeleteHistory={deleteHistoryEntry}
          selectedItem={askItem}
          selectedCardIndex={askCardIndex}
        />
      )}

      {page === "library" && (
        <LibraryPage
          items={items}
          creators={creators}
          error={itemsError}
          refreshItems={refreshItems}
          selectedItemId={libraryItemId}
          setSelectedItemId={(itemId) => {
            setLibraryItemId(itemId);
          }}
          selectedItem={libraryItem}
          selectedCardIndex={null}
          onDeleteItem={deleteLibraryItem}
        />
      )}

      {page === "add" && <AddPage refreshItems={refreshItems} />}
    </main>
  );
}

function AskPage(props: {
  query: string;
  setQuery: (value: string) => void;
  limit: number;
  setLimit: (value: number) => void;
  loadingAsk: boolean;
  askError: string;
  askResult: AskResult | null;
  debugTab: "evidence" | "stages" | "schema";
  setDebugTab: (value: "evidence" | "stages" | "schema") => void;
  history: HistoryEntry[];
  runAsk: () => void;
  onOpenCitation: (citation: Citation) => void;
  onLoadHistory: (entry: HistoryEntry) => void;
  onDeleteHistory: (historyId: string) => void;
  selectedItem: ItemDetail | null;
  selectedCardIndex: number | null;
}) {
  return (
    <section className="ask-workspace">
      <aside className="panel history-panel">
        <div className="panel-title"><span>History</span><span className="subtle">{props.history.length}</span></div>
        <div className="history-list">
          {props.history.length === 0 && <EmptyState text="提问历史会写入本地数据库。" />}
          {props.history.map((entry) => (
            <div key={entry.history_id} className="history-row">
              <button onClick={() => props.onLoadHistory(entry)}>
                <strong>{entry.query}</strong>
                <span>{formatDate(entry.created_at)} · {plainText(entry.answer_markdown).slice(0, 72)}</span>
              </button>
              <button className="mini-danger" title="删除历史" onClick={() => props.onDeleteHistory(entry.history_id)}>×</button>
            </div>
          ))}
        </div>
      </aside>

      <section className="ask-center">
        <section className="panel ask-panel">
          <div className="panel-title">
            <span>Ask</span>
            <span className="subtle">answer + citations + retrieval debug</span>
          </div>
          <textarea className="query-box" value={props.query} onChange={(event) => props.setQuery(event.target.value)} />
          <div className="ask-actions">
            <label className="inline-control">Limit
              <input type="number" min={1} max={12} value={props.limit} onChange={(event) => props.setLimit(Number(event.target.value))} />
            </label>
            <button className="primary" disabled={props.loadingAsk || !props.query.trim()} onClick={props.runAsk}>
              {props.loadingAsk ? "Running..." : "Ask"}
            </button>
          </div>
          {props.askError && <div className="error">{props.askError}</div>}
          {props.askResult ? <AnswerView result={props.askResult} /> : <EmptyState text="输入问题后运行 Ask。回答会以 Markdown 渲染，引用和召回细节在右侧查看。" />}
        </section>

        <section className="panel detail-panel embedded">
          <div className="panel-title">
            <span>Selected Normalized Note</span>
            {props.selectedItem && safeSourceLink(props.selectedItem.item) && (
              <a className="source-link" href={props.selectedItem.item.source_url} target="_blank">Open source</a>
            )}
          </div>
          {props.selectedItem ? (
            <ItemDetailView detail={props.selectedItem} selectedCardIndex={props.selectedCardIndex} />
          ) : (
            <EmptyState text="点击右侧 evidence card，这里会打开对应 item 并定位到 card。" />
          )}
        </section>
      </section>

      <section className="panel debug-panel">
        <div className="tabs">
          <button className={props.debugTab === "evidence" ? "active" : ""} onClick={() => props.setDebugTab("evidence")}>Evidence</button>
          <button className={props.debugTab === "stages" ? "active" : ""} onClick={() => props.setDebugTab("stages")}>Retrieval</button>
          <button className={props.debugTab === "schema" ? "active" : ""} onClick={() => props.setDebugTab("schema")}>Schema</button>
        </div>
        {props.askResult ? (
          <DebugView result={props.askResult} tab={props.debugTab} onOpenCitation={props.onOpenCitation} />
        ) : (
          <EmptyState text="运行 Ask 后，这里会显示按 item 分组的证据、BM25/vector/rerank 结果和 parser schema。" />
        )}
      </section>
    </section>
  );
}

function LibraryPage(props: {
  items: ItemSummary[];
  creators: string[];
  error: string;
  refreshItems: () => void;
  selectedItemId: string | null;
  setSelectedItemId: (itemId: string) => void;
  selectedItem: ItemDetail | null;
  selectedCardIndex: number | null;
  onDeleteItem: (itemId: string) => void;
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

  return (
    <section className="library-workspace">
      <section className="panel library-list">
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
              <span>{item.creator || "unknown"}</span>
              <span>{formatDate(item.published_at)}</span>
              <span className="badges">
                <Badge>{item.source_type_label || item.source_type}</Badge>
                <Badge tone={item.normalized_status === "succeeded" ? "good" : "warn"}>{item.topic_card_count} cards</Badge>
              </span>
              <button
                className="danger"
                onClick={(event) => {
                  event.stopPropagation();
                  props.onDeleteItem(item.item_id);
                }}
              >
                删除
              </button>
            </div>
          ))}
        </div>
      </section>
      <section className="panel detail-panel library-detail">
        <div className="panel-title">
          <span>Normalized Note</span>
          {props.selectedItem && safeSourceLink(props.selectedItem.item) && (
            <a className="source-link" href={props.selectedItem.item.source_url} target="_blank">Open source</a>
          )}
        </div>
        {props.selectedItem ? (
          <ItemDetailView detail={props.selectedItem} selectedCardIndex={props.selectedCardIndex} />
        ) : (
          <EmptyState text="选择一个 item 查看 normalized note。" />
        )}
      </section>
    </section>
  );
}

function AddPage({ refreshItems }: { refreshItems: () => void }) {
  const [target, setTarget] = useState("");
  const [adding, setAdding] = useState(false);
  const [result, setResult] = useState<Array<Record<string, unknown>> | null>(null);
  const [error, setError] = useState("");

  async function submit() {
    setAdding(true);
    setError("");
    setResult(null);
    try {
      const response = await api.add(target);
      setResult(response.results);
      refreshItems();
    } catch (err) {
      setError(String(err));
    } finally {
      setAdding(false);
    }
  }

  return (
    <section className="add-workspace">
      <section className="panel add-panel">
        <div className="panel-title">
          <span>Add Source</span>
          <span className="subtle">URL, local path, or Tencent Meeting cURL</span>
        </div>
        <textarea
          className="add-box"
          value={target}
          onChange={(event) => setTarget(event.target.value)}
          placeholder={"粘贴 Bilibili / 小红书 / 知识星球 URL、本地文件路径，或 Chrome DevTools 的 Copy as cURL (bash)。\n\n腾讯会议建议直接整段粘贴 curl，不需要在命令行处理引号。"}
        />
        <div className="ask-actions">
          <button className="primary" disabled={adding || !target.trim()} onClick={submit}>{adding ? "Adding..." : "Add"}</button>
        </div>
        {error && <div className="error">{error}</div>}
        {result && <JsonBlock data={result} />}
      </section>
      <section className="panel source-guide">
        <div className="panel-title"><span>Supported inputs</span></div>
        <div className="guide-grid">
          <Guide title="Bilibili" text="单视频 URL 或作者空间页。需要登录时先用 CLI login-bilibili。" />
          <Guide title="小红书回放" text="粘贴直播回放分享链接。页面不会把这类临时分享链接当作稳定 source link 展示。" />
          <Guide title="腾讯会议" text="从 Chrome Network 复制 Copy as cURL (bash)，整段粘贴到左侧。" />
          <Guide title="知识星球" text="粘贴已支持 group URL。token 和 user-agent 仍通过环境变量配置。" />
          <Guide title="本地文档" text="粘贴 pdf/md/txt 文件路径或目录路径。" />
        </div>
      </section>
    </section>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="metric"><strong>{value}</strong><span>{label}</span></div>;
}

function Guide({ title, text }: { title: string; text: string }) {
  return <article className="guide-card"><h3>{title}</h3><p>{text}</p></article>;
}

function Badge({ children, tone }: { children: React.ReactNode; tone?: "good" | "warn" }) {
  return <span className={`badge ${tone || ""}`}>{children}</span>;
}

function AnswerView({ result }: { result: AskResult }) {
  return (
    <div className="answer-layout">
      <div className="answer-markdown">
        <ReactMarkdown>{result.answer_markdown || "No answer."}</ReactMarkdown>
      </div>
    </div>
  );
}

function DebugView({ result, tab, onOpenCitation }: { result: AskResult; tab: string; onOpenCitation: (citation: Citation) => void }) {
  if (tab === "schema") {
    return <JsonBlock data={{ schema: result.schema, answerability: result.answerability }} />;
  }
  if (tab === "stages") {
    return (
      <div className="stage-stack">
        <Stage title="Grouped hits" hits={result.retrieval.grouped_hits} />
        <Stage title="Reranked cards" hits={result.retrieval.hits} />
        <Stage title="BM25 hits" hits={result.retrieval.bm25_hits} />
        <Stage title="Vector hits" hits={result.retrieval.vector_hits} />
      </div>
    );
  }
  return <EvidenceByItem citations={result.citations} onOpenCitation={onOpenCitation} />;
}

function EvidenceByItem({ citations, onOpenCitation }: { citations: Citation[]; onOpenCitation: (citation: Citation) => void }) {
  const groups = useMemo(() => {
    const map = new Map<string, { item: Citation; cards: Citation[] }>();
    for (const citation of citations) {
      const existing = map.get(citation.item_id);
      if (existing) existing.cards.push(citation);
      else map.set(citation.item_id, { item: citation, cards: [citation] });
    }
    return Array.from(map.values());
  }, [citations]);

  return (
    <div className="evidence-list">
      {groups.map((group) => (
        <article key={group.item.item_id} className="evidence-item">
          <header>
            <strong>{group.item.title}</strong>
            <span>{group.item.creator} · {formatDate(group.item.published_at)}</span>
          </header>
          <div className="evidence-card-list">
            {group.cards.map((citation) => (
              <button key={citation.id} className="evidence-card" onClick={() => onOpenCitation(citation)}>
                <span className="evidence-id">{citation.id}</span>
                <span className="card-label">Card {citation.card_index}</span>
                <strong>{citation.topic}</strong>
                <small>score {formatScore(citation.score)} · {(citation.candidate_sources || []).join(" + ")}</small>
              </button>
            ))}
          </div>
        </article>
      ))}
    </div>
  );
}

function Stage({ title, hits }: { title: string; hits: Array<Record<string, any>> }) {
  return (
    <details open={title === "Grouped hits"} className="stage">
      <summary>{title} <span>{hits?.length || 0}</span></summary>
      {(hits || []).slice(0, 12).map((hit, index) => {
        const cards = hit.cards || [];
        return (
          <div className="stage-hit" key={`${title}-${index}`}>
            <strong>{hit.topic || hit.title || hit.item_id}</strong>
            <small>{hit.creator} · {formatDate(hit.published_at)} · score {formatScore(hit.score)}</small>
            {cards.slice(0, 2).map((card: Record<string, any>) => <p key={card.card_index}>{card.topic}: {card.summary}</p>)}
            {!cards.length && hit.summary && <p>{hit.summary}</p>}
          </div>
        );
      })}
    </details>
  );
}

function ItemDetailView({ detail, selectedCardIndex }: { detail: ItemDetail; selectedCardIndex: number | null }) {
  const note = detail.normalized?.note_json;
  const cardRefs = useRef<Record<number, HTMLElement | null>>({});

  useEffect(() => {
    if (!selectedCardIndex) return;
    window.setTimeout(() => {
      cardRefs.current[selectedCardIndex]?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 80);
  }, [selectedCardIndex, detail.item.item_id]);

  if (!note) {
    return <EmptyState text="这个 item 还没有 normalized note。" />;
  }
  return (
    <div className="note-view">
      <div className="note-header">
        <h2>{note.canonical_title || detail.item.title}</h2>
        <p>{detail.item.creator} · {formatDate(detail.item.published_at)} · {detail.item.source_type}</p>
        <div className="badges">
          <Badge>{note.source_shape || "unknown shape"}</Badge>
          <Badge>{note.coverage_density || "unknown density"}</Badge>
          {(note.organizations || []).map((org) => <Badge key={org}>{org}</Badge>)}
          {(note.series || []).map((series) => <Badge key={series.id || series.name}>{series.name || series.id}</Badge>)}
        </div>
      </div>
      <section className="note-section">
        <h3>Description</h3>
        <p>{note.doc_description || "No description."}</p>
      </section>
      <section className="note-section">
        <h3>Summary</h3>
        <p>{note.doc_summary || "No summary."}</p>
      </section>
      <TermCloud title="Primary topics" terms={note.primary_topics || []} />
      <TermCloud title="Canonical terms" terms={note.canonical_terms || []} />
      <div className="topic-card-grid">
        {(note.topic_cards || []).map((card, index) => {
          const cardIndex = index + 1;
          return (
            <TopicCardView
              key={`${card.topic}-${index}`}
              card={card}
              index={cardIndex}
              selected={selectedCardIndex === cardIndex}
              refCallback={(element) => {
                cardRefs.current[cardIndex] = element;
              }}
            />
          );
        })}
      </div>
      <details className="raw-json">
        <summary>Raw normalized JSON</summary>
        <JsonBlock data={note} />
      </details>
    </div>
  );
}

function TopicCardView({ card, index, selected, refCallback }: { card: TopicCard; index: number; selected: boolean; refCallback: (element: HTMLElement | null) => void }) {
  return (
    <article ref={refCallback} className={`topic-card ${selected ? "selected" : ""}`}>
      <div className="topic-index">{index}</div>
      <h3>{card.topic}</h3>
      <div className="badges">{(card.types || []).map((type) => <Badge key={type}>{type}</Badge>)}</div>
      <p>{card.summary}</p>
      <ul>
        {(card.details || []).map((detail) => <li key={detail}>{detail}</li>)}
      </ul>
      <TermCloud title="Terms" terms={[...(card.canonical_terms || []), ...(card.surface_terms || [])]} compact />
    </article>
  );
}

function TermCloud({ title, terms, compact }: { title: string; terms: string[]; compact?: boolean }) {
  if (!terms.length) return null;
  return (
    <section className={compact ? "term-cloud compact" : "term-cloud"}>
      <h3>{title}</h3>
      <div>{terms.map((term) => <span key={term}>{term}</span>)}</div>
    </section>
  );
}

function JsonBlock({ data }: { data: unknown }) {
  return <pre className="json-block">{JSON.stringify(data, null, 2)}</pre>;
}

function EmptyState({ text }: { text: string }) {
  return <div className="empty-state">{text}</div>;
}

function safeSourceLink(item: ItemSummary) {
  return item.source_url && !["tencent_meeting_recording", "xiaohongshu_live_replay"].includes(item.source_type);
}

function plainText(markdown: string) {
  return markdown.replace(/[#*_`>|[\]()]/g, " ").replace(/\s+/g, " ").trim();
}

function formatDate(value: string) {
  if (!value) return "no date";
  return value.slice(0, 10);
}

function formatScore(value: unknown) {
  const number = Number(value || 0);
  return Number.isFinite(number) ? number.toFixed(3) : "-";
}

createRoot(document.getElementById("root")!).render(<App />);
