import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import ReactMarkdown from "react-markdown";
import { toPng } from "html-to-image";
import "./styles.css";

type Page = "ask" | "library" | "add" | "series" | "settings";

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
  normalized_error: string;
  health_status: "ok" | "warn" | "error";
  health_label: string;
  health_reason: string;
  can_resume: boolean;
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
  tables?: Array<{
    title?: string;
    columns?: string[];
    rows?: string[][];
    notes?: string;
  }>;
  canonical_terms: string[];
  surface_terms: string[];
  instruments: string[];
  entities: string[];
  time_horizon: string;
  evidence_refs: string[];
  quality_flags?: string[];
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
  normalize_stage_runs: NormalizeStageRun[];
  model_note: string | null;
  visual_enhanced_report: string | null;
  visual_source_notes: string | null;
  visual_enhanced_cost: VisualEnhancedCost | null;
  extracted_files: Array<{ name: string; rel_path: string; size_bytes: number }>;
  raw_files: Array<{ name: string; rel_path: string; size_bytes: number }>;
};

type TokenUsage = {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
};

type NormalizeStageRun = {
  stage: string;
  status: string;
  model: string;
  usage_json?: TokenUsage;
  updated_at?: string;
  error_text?: string | null;
};

type VisualEnhancedCost = {
  generated_at?: string;
  frame_selection?: {
    model?: string;
    usage?: TokenUsage;
  };
  vision?: {
    model?: string;
    usage?: TokenUsage;
  };
  stages?: Array<{
    stage: string;
    model: string;
    usage?: TokenUsage;
    estimated_cny?: number;
    metadata_file?: string;
    artifact_files?: Record<string, unknown>;
  }>;
  total?: {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    estimated_cny?: number;
  };
  pricing?: Record<string, unknown>;
};

type Citation = {
  id: string;
  item_id: string;
  title: string;
  creator: string;
  published_at: string;
  source_url: string;
  card_index: number | null;
  topic: string;
  summary?: string;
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

type AddPreset = {
  preset_id: string;
  label: string;
  target: string;
  created_at: string;
  updated_at: string;
};

type AddJob = {
  job_id: string;
  status: string;
  targets: string[];
  current_target_index: number;
  current_target: string;
  steps: Array<Record<string, any>>;
  results: Array<Record<string, any>>;
  errors: Array<Record<string, any>>;
  logs: string[];
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
};

type AddTargetMetadata = {
  display_title?: string;
  organization_name?: string;
  author_name?: string;
};

type SeriesDefinition = {
  id?: string;
  series_id?: string;
  name: string;
  description?: string;
  query_description?: string;
  classifier_description?: string;
  organization_name?: string;
  creators: string[];
  source_types: string[];
  enabled?: boolean;
};

type AppSetting = {
  key: string;
  label: string;
  group: string;
  is_secret: boolean;
  value: string;
  has_value: boolean;
  masked_value: string;
  source: string;
  updated_at?: string;
};

type BilibiliAuthStatus = {
  tool_available: boolean;
  bbdown_path?: string | null;
  cookie_file?: string | null;
  cookie_present: boolean;
  required_cookie_keys_present: boolean;
  online_checked: boolean;
  logged_in: boolean;
  expires_at?: string;
  uname?: string;
  mid?: string;
  error?: string;
};

type ZsxqAuthStatus = {
  configured: boolean;
  valid: boolean;
  online_checked: boolean;
  groups_count?: number;
  visible_group?: boolean | null;
  source?: string;
  error?: string;
};

type BilibiliQrLogin = {
  login_id: string;
  qrcode_url: string;
  qrcode_data_url: string;
  expires_at: string;
};

type BilibiliQrPoll = {
  status: "waiting_scan" | "waiting_confirm" | "expired" | "succeeded" | "unknown";
  code: number;
  message?: string;
  logged_in?: boolean;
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
  createAddJob(targets: string[], metadataByTarget: Record<string, AddTargetMetadata> = {}): Promise<AddJob> {
    return request("/api/add-jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ targets, metadata_by_target: metadataByTarget, normalize: true, classify_series: true, index: true })
    });
  },
  addJobs(): Promise<{ jobs: AddJob[] }> {
    return request("/api/add-jobs");
  },
  addPresets(): Promise<{ presets: AddPreset[] }> {
    return request("/api/add-presets");
  },
  createPreset(label: string, target: string): Promise<AddPreset> {
    return request("/api/add-presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label, target })
    });
  },
  deletePreset(presetId: string): Promise<{ deleted: number }> {
    return request(`/api/add-presets/${encodeURIComponent(presetId)}`, { method: "DELETE" });
  },
  history(): Promise<{ history: HistoryEntry[] }> {
    return request("/api/ask-history");
  },
  deleteHistory(historyId: string): Promise<{ deleted: number }> {
    return request(`/api/ask-history/${encodeURIComponent(historyId)}`, { method: "DELETE" });
  },
  deleteItem(itemId: string): Promise<Record<string, unknown>> {
    return request(`/api/items/${encodeURIComponent(itemId)}`, { method: "DELETE" });
  },
  resumeItem(itemId: string): Promise<AddJob> {
    return request(`/api/items/${encodeURIComponent(itemId)}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ extract: true, normalize: true, classify_series: true, index: true })
    });
  },
  series(): Promise<{ series: SeriesDefinition[] }> {
    return request("/api/series");
  },
  saveSeries(series: SeriesDefinition): Promise<Record<string, unknown>> {
    return request("/api/series", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(series)
    });
  },
  deleteSeries(seriesId: string): Promise<{ deleted: number }> {
    return request(`/api/series/${encodeURIComponent(seriesId)}`, { method: "DELETE" });
  },
  classifyAllSeries(): Promise<{ results: Array<Record<string, unknown>> }> {
    return request("/api/series/classify", { method: "POST" });
  },
  settings(): Promise<{ settings: AppSetting[] }> {
    return request("/api/settings");
  },
  saveSetting(key: string, value: string, isSecret: boolean): Promise<Record<string, unknown>> {
    return request("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, value, is_secret: isSecret })
    });
  },
  deleteSetting(key: string): Promise<{ deleted: number }> {
    return request(`/api/settings/${encodeURIComponent(key)}`, { method: "DELETE" });
  },
  bilibiliAuthStatus(): Promise<BilibiliAuthStatus> {
    return request("/api/auth/bilibili/status?online=true");
  },
  startBilibiliQrLogin(): Promise<BilibiliQrLogin> {
    return request("/api/auth/bilibili/qr-login", { method: "POST" });
  },
  pollBilibiliQrLogin(loginId: string): Promise<BilibiliQrPoll> {
    return request(`/api/auth/bilibili/qr-login/${encodeURIComponent(loginId)}`);
  },
  cancelBilibiliQrLogin(loginId: string): Promise<{ deleted: number }> {
    return request(`/api/auth/bilibili/qr-login/${encodeURIComponent(loginId)}`, { method: "DELETE" });
  },
  zsxqAuthStatus(): Promise<ZsxqAuthStatus> {
    return request("/api/auth/zsxq/status");
  }
};

async function request<T>(input: string, init?: RequestInit): Promise<T> {
  const response = await fetch(input, init);
  const contentType = response.headers.get("content-type") || "";
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${text}`);
  }
  if (!contentType.includes("application/json")) {
    const text = await response.text();
    throw new Error(`Expected JSON from ${input}, got ${contentType || "unknown content type"}: ${text.slice(0, 120)}`);
  }
  return response.json() as Promise<T>;
}

async function exportElementAsPng(element: HTMLElement | null, filename: string) {
  if (!element) return;
  const dataUrl = await toPng(element, {
    cacheBust: true,
    pixelRatio: 2,
    backgroundColor: getComputedStyle(document.body).backgroundColor || "#f4f1ea",
    filter: (node) => !(node instanceof HTMLElement && node.classList.contains("no-export")),
  });
  const link = document.createElement("a");
  link.download = `${safeFilename(filename)}.png`;
  link.href = dataUrl;
  link.click();
}

function exportElementAsPdf(element: HTMLElement | null, title: string) {
  if (!element) return;
  const printWindow = window.open("", "_blank", "width=1200,height=900");
  if (!printWindow) return;
  const html = element.outerHTML;
  printWindow.document.write(`<!doctype html>
<html data-theme="${document.documentElement.dataset.theme || "light"}">
<head>
  <meta charset="utf-8" />
  <title>${escapeHtml(title)}</title>
  <style>${collectPageStyles()}</style>
  <style>
    @page { margin: 16mm; }
    html, body { min-width: 0 !important; background: #f7f3eb !important; }
    body { padding: 0 !important; }
    .export-surface { box-shadow: none !important; border-radius: 18px !important; }
    .no-export { display: none !important; }
  </style>
</head>
<body>
  ${html}
  <script>window.addEventListener("load", () => setTimeout(() => { window.print(); }, 250));</script>
</body>
</html>`);
  printWindow.document.close();
}

function collectPageStyles() {
  const chunks: string[] = [];
  for (const sheet of Array.from(document.styleSheets)) {
    try {
      chunks.push(Array.from(sheet.cssRules).map((rule) => rule.cssText).join("\n"));
    } catch {
      if (sheet.href) chunks.push(`@import url("${sheet.href}");`);
    }
  }
  return chunks.join("\n");
}

function safeFilename(value: string) {
  return (value || "export")
    .replace(/[\\/:*?"<>|]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 90) || "export";
}

function escapeHtml(value: string) {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function App() {
  const [page, setPage] = useState<Page>(() => pageFromHash());
  const [theme, setTheme] = useState<"light" | "dark">(() => loadTheme());
  const [items, setItems] = useState<ItemSummary[]>([]);
  const [creators, setCreators] = useState<string[]>([]);
  const [itemsError, setItemsError] = useState("");
  const [askItemId, setAskItemId] = useState<string | null>(null);
  const [askCardIndex, setAskCardIndex] = useState<number | null>(null);
  const [askItem, setAskItem] = useState<ItemDetail | null>(null);
  const [libraryItemId, setLibraryItemId] = useState<string | null>(null);
  const [libraryItem, setLibraryItem] = useState<ItemDetail | null>(null);
  const [query, setQuery] = useState("最近有什么新的观点和计划");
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
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("pkb.theme", theme);
  }, [theme]);

  useEffect(() => {
    const onHashChange = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHashChange);
    if (!window.location.hash) {
      window.history.replaceState(null, "", "#ask");
    }
    return () => window.removeEventListener("hashchange", onHashChange);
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
    setAskCardIndex(citation.card_index ? Number(citation.card_index) : null);
  }

  function loadHistoryEntry(entry: HistoryEntry) {
    setQuery(entry.query);
    setAskResult(entry.result);
    navigatePage("ask");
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

  async function resumeLibraryItem(itemId: string) {
    try {
      const job = await api.resumeItem(itemId);
      window.alert(`已开始继续处理：${job.job_id.slice(0, 8)}。可在 Add 页面查看 Pipeline Status。`);
      await refreshItems();
    } catch (error) {
      window.alert(`继续处理失败：${String(error)}`);
    }
  }

  return (
    <main className="shell">
      <header className="topbar">
        <div className="brand-lockup" aria-label="Personal KB">
          <div className="brand-mark" aria-hidden="true">KB</div>
          <div>
            <h1>Personal KB</h1>
            <p className="eyebrow">Research workspace</p>
          </div>
        </div>
        <div className="top-chrome">
          <nav className="nav">
            <button className={page === "ask" ? "active" : ""} onClick={() => navigatePage("ask")}>Ask</button>
            <button className={page === "library" ? "active" : ""} onClick={() => navigatePage("library")}>Library</button>
            <button className={page === "add" ? "active" : ""} onClick={() => navigatePage("add")}>Add</button>
            <button className={page === "series" ? "active" : ""} onClick={() => navigatePage("series")}>Series</button>
            <button className={page === "settings" ? "active" : ""} onClick={() => navigatePage("settings")}>Settings</button>
          </nav>
          <button
            className="theme-toggle"
            onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
            title={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
          >
            <span aria-hidden="true" />
            {theme === "dark" ? "Light" : "Dark"}
          </button>
        </div>
        <div className="top-meta" aria-label="Library stats">
          <span>{items.length} items</span>
          <span>{items.reduce((sum, item) => sum + item.topic_card_count, 0)} cards</span>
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
          setSelectedItemId={setLibraryItemId}
          selectedItem={libraryItem}
          selectedCardIndex={null}
          onDeleteItem={deleteLibraryItem}
          onResumeItem={resumeLibraryItem}
        />
      )}

      {page === "add" && <AddPage refreshItems={refreshItems} />}
      {page === "series" && <SeriesPage refreshItems={refreshItems} />}
      {page === "settings" && <SettingsPage />}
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
                <span>{formatDateTime(entry.created_at)}</span>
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
          </div>
          <textarea className="query-box" value={props.query} onChange={(event) => props.setQuery(event.target.value)} />
          <div className="ask-actions">
            <label className="inline-control">References
              <input type="number" min={1} max={12} value={props.limit} onChange={(event) => props.setLimit(Number(event.target.value))} />
            </label>
            <button className="primary" disabled={props.loadingAsk || !props.query.trim()} onClick={props.runAsk}>
              {props.loadingAsk ? "Running..." : "Ask"}
            </button>
          </div>
          {props.askError && <div className="error">{props.askError}</div>}
          {props.askResult ? <AnswerView result={props.askResult} /> : <EmptyState text="Ask a question to start." />}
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
            <EmptyState text="Select evidence to open a note." />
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
          <EmptyState text="No evidence yet." />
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
              <span>{item.creator || "unknown"}</span>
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

function AddPage({ refreshItems }: { refreshItems: () => void }) {
  const [targets, setTargets] = useState<string[]>([""]);
  const [targetCount, setTargetCount] = useState(1);
  const [presetLabel, setPresetLabel] = useState("");
  const [presetTarget, setPresetTarget] = useState("");
  const [presets, setPresets] = useState<AddPreset[]>([]);
  const [jobs, setJobs] = useState<AddJob[]>([]);
  const [presetDialogOpen, setPresetDialogOpen] = useState(false);
  const [metadataDialog, setMetadataDialog] = useState<{
    targets: string[];
    pendingTargets: string[];
    metadata: Record<string, AddTargetMetadata>;
    current: string;
  } | null>(null);
  const [error, setError] = useState("");
  const [presetError, setPresetError] = useState("");
  const activeJob = jobs.find((job) => ["queued", "running"].includes(job.status)) || null;

  useEffect(() => {
    refreshPresets();
    refreshJobs();
    const timer = window.setInterval(() => {
      refreshJobs();
    }, 2000);
    return () => window.clearInterval(timer);
  }, []);

  async function refreshPresets() {
    try {
      const response = await api.addPresets();
      setPresets(response.presets);
      setPresetError("");
    } catch (err) {
      setPresetError(String(err));
    }
  }

  async function refreshJobs() {
    try {
      const response = await api.addJobs();
      setJobs(response.jobs);
      if (response.jobs.some((job) => ["succeeded", "completed_with_errors"].includes(job.status))) {
        refreshItems();
      }
    } catch (err) {
      setError(String(err));
    }
  }

  async function submit(overrideTargets?: string[], overrideMetadata?: Record<string, AddTargetMetadata>) {
    const values = (overrideTargets ?? targets).map((target) => target.trim()).filter(Boolean);
    if (!values.length) return;
    const metadata = overrideMetadata || {};
    const missingTencentMeta = values.filter((target) => isTencentMeetingCurl(target) && !hasTencentMeetingMetadata(metadata[target]));
    if (missingTencentMeta.length) {
      const [current, ...rest] = missingTencentMeta;
      setMetadataDialog({
        targets: values,
        pendingTargets: rest,
        metadata,
        current
      });
      return;
    }
    setError("");
    try {
      await api.createAddJob(values, metadata);
      await refreshJobs();
    } catch (err) {
      setError(String(err));
    }
  }

  async function savePreset() {
    const label = presetLabel.trim();
    const value = presetTarget.trim();
    if (!label || !value) {
      setPresetError("预设名称和链接都不能为空。");
      return;
    }
    try {
      await api.createPreset(label, value);
      setPresetLabel("");
      setPresetTarget("");
      setPresetDialogOpen(false);
      await refreshPresets();
    } catch (err) {
      setPresetError(String(err));
    }
  }

  async function deletePreset(presetId: string) {
    if (!window.confirm("删除这个 add 预设？")) return;
    try {
      await api.deletePreset(presetId);
      await refreshPresets();
    } catch (err) {
      setPresetError(String(err));
    }
  }

  function runPreset(preset: AddPreset) {
    if (activeJob) {
      setError("已有 add pipeline 正在运行，完成后再执行新的预设。");
      return;
    }
    if (!window.confirm(`执行预设「${preset.label}」？会自动完成 add、normalize、series 分类和 index。`)) return;
    submit([preset.target]);
  }

  function saveCurrentMetadata(meta: AddTargetMetadata) {
    if (!metadataDialog) return;
    const metadata = { ...metadataDialog.metadata, [metadataDialog.current]: meta };
    const [next, ...rest] = metadataDialog.pendingTargets;
    if (next) {
      setMetadataDialog({ ...metadataDialog, metadata, current: next, pendingTargets: rest });
      return;
    }
    const targetsToSubmit = metadataDialog.targets;
    setMetadataDialog(null);
    submit(targetsToSubmit, metadata);
  }

  function setTargetAt(index: number, value: string) {
    setTargets((previous) => {
      const next = [...previous];
      next[index] = value;
      return next;
    });
  }

  function resizeTargets(count: number) {
    const nextCount = Math.max(1, Math.min(count, 10));
    setTargetCount(nextCount);
    setTargets((previous) => {
      const next = [...previous];
      while (next.length < nextCount) next.push("");
      return next.slice(0, nextCount);
    });
  }

  return (
    <section className="add-workspace">
      <div className="add-main-column">
        <section className="panel add-panel">
          <div className="panel-title">
            <span>Add Source</span>
          </div>
          <div className="add-target-header">
            <label className="inline-control">Inputs
              <select value={targetCount} onChange={(event) => resizeTargets(Number(event.target.value))}>
                {Array.from({ length: 10 }, (_, index) => index + 1).map((count) => <option key={count} value={count}>{count}</option>)}
              </select>
            </label>
          </div>
          <div className="target-stack">
            {Array.from({ length: targetCount }, (_, index) => (
              <textarea
                key={index}
                className="add-box"
                value={targets[index] || ""}
                onChange={(event) => setTargetAt(index, event.target.value)}
                placeholder={index === 0
                  ? "粘贴 Bilibili / 小红书 / 知识星球 URL、本地文件路径，或 Chrome DevTools 的 Copy as cURL (bash)。"
                  : `第 ${index + 1} 个来源，留空则跳过。`}
              />
            ))}
          </div>
          <div className="ask-actions">
            <button className="primary" disabled={Boolean(activeJob) || !targets.some((value) => value.trim())} onClick={() => submit()}>
              {activeJob ? "Adding..." : "Add"}
            </button>
          </div>
          {error && <div className="error">{error}</div>}
          {presetError && <div className="error">{presetError}</div>}
        </section>

        <section className="panel preset-panel">
          <div className="panel-title">
            <span>Presets</span>
            <button className="ghost" onClick={() => {
              setPresetDialogOpen(true);
              setPresetLabel("");
              setPresetTarget("");
              setPresetError("");
            }}>添加预设</button>
          </div>
          <div className="preset-strip">
            {presets.length === 0 && <span className="preset-empty">暂无预设</span>}
            {presets.map((preset) => (
              <button className="preset-chip" key={preset.preset_id} onClick={() => runPreset(preset)} title={preset.target}>
                <span>{preset.label}</span>
                <span
                  className="preset-chip-delete"
                  title="删除预设"
                  onClick={(event) => {
                    event.stopPropagation();
                    deletePreset(preset.preset_id);
                  }}
                >
                  ×
                </span>
              </button>
            ))}
          </div>
        </section>

        <section className="panel job-panel">
          <div className="panel-title"><span>Pipeline Status</span><button className="ghost" onClick={refreshJobs}>Refresh</button></div>
          <AddJobsView jobs={jobs} />
        </section>

        {presetDialogOpen && (
          <div className="modal-backdrop" onClick={() => setPresetDialogOpen(false)}>
            <div className="modal-card" onClick={(event) => event.stopPropagation()}>
              <div className="panel-title">
                <span>添加预设</span>
                <button className="mini-danger" onClick={() => setPresetDialogOpen(false)}>×</button>
              </div>
              <div className="modal-body">
                <label>预设名
                  <input
                    className="input"
                    value={presetLabel}
                    onChange={(event) => setPresetLabel(event.target.value)}
                    placeholder="例如：常看的作者空间"
                  />
                </label>
                <label>链接或 add 内容
                  <textarea
                    className="modal-textarea"
                    value={presetTarget}
                    onChange={(event) => setPresetTarget(event.target.value)}
                    placeholder="粘贴稳定 URL，例如 B站空间页或知识星球 group URL"
                  />
                </label>
                <div className="modal-actions">
                  <button className="ghost" onClick={() => setPresetDialogOpen(false)}>取消</button>
                  <button className="primary" disabled={!presetLabel.trim() || !presetTarget.trim()} onClick={savePreset}>保存</button>
                </div>
              </div>
            </div>
          </div>
        )}
        {metadataDialog && (
          <TencentMeetingMetaDialog
            target={metadataDialog.current}
            onCancel={() => setMetadataDialog(null)}
            onSave={saveCurrentMetadata}
          />
        )}
      </div>
    </section>
  );
}

function TencentMeetingMetaDialog(props: {
  target: string;
  onCancel: () => void;
  onSave: (metadata: AddTargetMetadata) => void;
}) {
  const [displayTitle, setDisplayTitle] = useState("");
  const [organizationName, setOrganizationName] = useState("");
  const [authorName, setAuthorName] = useState("");
  const filename = extractTencentMeetingFilename(props.target);
  return (
    <div className="modal-backdrop" onClick={props.onCancel}>
      <div className="modal-card" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>腾讯会议信息</span>
          <button className="mini-danger" onClick={props.onCancel}>×</button>
        </div>
        <div className="modal-body">
          <p className="modal-help">
            这类来源无法从临时下载链接稳定获取标题和作者。请补充元数据，避免导入后显示 unknown。
            {filename && <><br />检测到文件：{filename}</>}
          </p>
          <label>标题标记
            <input className="input" value={displayTitle} onChange={(event) => setDisplayTitle(event.target.value)} placeholder="例如：周会、内部分享、访谈" />
          </label>
          <label>作者 / 主讲人
            <input className="input" value={authorName} onChange={(event) => setAuthorName(event.target.value)} placeholder="用于 Library 过滤和查询 parser" />
          </label>
          <label>组织
            <input className="input" value={organizationName} onChange={(event) => setOrganizationName(event.target.value)} placeholder="可选，用于 organization filter" />
          </label>
          <div className="modal-actions">
            <button className="ghost" onClick={props.onCancel}>取消</button>
            <button
              className="primary"
              disabled={!displayTitle.trim() && !authorName.trim() && !organizationName.trim()}
              onClick={() => props.onSave({
                display_title: displayTitle.trim(),
                author_name: authorName.trim(),
                organization_name: organizationName.trim()
              })}
            >
              继续导入
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function SeriesPage({ refreshItems }: { refreshItems: () => void }) {
  const emptySeries: SeriesDefinition = {
    series_id: "",
    name: "",
    query_description: "",
    classifier_description: "",
    organization_name: "",
    creators: [],
    source_types: [],
    enabled: true
  };
  const [series, setSeries] = useState<SeriesDefinition[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [draft, setDraft] = useState<SeriesDefinition>(emptySeries);
  const [newDialogOpen, setNewDialogOpen] = useState(false);
  const [newDraft, setNewDraft] = useState<SeriesDefinition>(emptySeries);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const selected = series.find((row) => seriesId(row) === selectedId);

  useEffect(() => {
    refreshSeries();
  }, []);

  async function refreshSeries() {
    try {
      const response = await api.series();
      setSeries(response.series);
      setError("");
      if (!selectedId && response.series.length) {
        setSelectedId(seriesId(response.series[0]));
        setDraft(normalizeSeriesDraft(response.series[0]));
      }
    } catch (err) {
      setError(String(err));
    }
  }

  function selectSeries(row: SeriesDefinition) {
    setSelectedId(seriesId(row));
    setDraft(normalizeSeriesDraft(row));
    setMessage("");
    setError("");
  }

  function newSeries() {
    setNewDraft(emptySeries);
    setNewDialogOpen(true);
    setMessage("");
    setError("");
  }

  async function saveSeries(payload: SeriesDefinition = draft) {
    try {
      await api.saveSeries({
        ...payload,
        series_id: String(payload.series_id || payload.id || "").trim(),
        creators: payload.creators,
        source_types: payload.source_types
      });
      setMessage("Series 已保存。");
      await refreshSeries();
    } catch (err) {
      setError(String(err));
    }
  }

  async function deleteSeries() {
    const id = String(draft.series_id || draft.id || "").trim();
    if (!id || !window.confirm(`删除 series ${id}？已写入 note 的旧 tag 不会自动清掉，需要重扫。`)) return;
    await api.deleteSeries(id);
    newSeries();
    await refreshSeries();
  }

  async function classifyAll() {
    setMessage("正在重扫 series...");
    setError("");
    try {
      const response = await api.classifyAllSeries();
      const updated = response.results.filter((row) => row.status === "updated").length;
      setMessage(`重扫完成：${updated} 个 item 更新。`);
      await refreshItems();
    } catch (err) {
      setError(String(err));
    }
  }

  return (
    <section className="management-workspace">
      <section className="panel management-list">
        <div className="panel-title">
          <span>Series</span>
          <button className="ghost" onClick={newSeries}>New Series</button>
        </div>
        <div className="series-list">
          {series.map((row) => (
            <button key={seriesId(row)} className={`series-row ${seriesId(row) === selectedId ? "active" : ""}`} onClick={() => selectSeries(row)}>
              <strong>{row.name}</strong>
              <span>{seriesId(row)} · {(row.source_types || []).join(", ") || "all sources"}</span>
              <small>{row.description || row.query_description || "No description"}</small>
            </button>
          ))}
        </div>
      </section>
      <section className="panel management-detail">
        <div className="panel-title">
          <span>{selected ? "Edit Series" : "Select a Series"}</span>
          <button className="ghost" onClick={classifyAll}>重扫全部</button>
        </div>
        <div className="form-grid">
          <label>Series ID
            <input className="input" value={String(draft.series_id || draft.id || "")} onChange={(event) => setDraft({ ...draft, series_id: event.target.value })} placeholder="weekly_wrap" />
          </label>
          <label>Name
            <input className="input" value={draft.name || ""} onChange={(event) => setDraft({ ...draft, name: event.target.value })} placeholder="WEEKLY WRAP" />
          </label>
          <label>Organization
            <input className="input" value={draft.organization_name || ""} onChange={(event) => setDraft({ ...draft, organization_name: event.target.value })} placeholder="可选组织名" />
          </label>
          <label>Enabled
            <select className="input" value={draft.enabled === false ? "0" : "1"} onChange={(event) => setDraft({ ...draft, enabled: event.target.value === "1" })}>
              <option value="1">Enabled</option>
              <option value="0">Disabled</option>
            </select>
          </label>
          <label className="wide">Search description
            <textarea className="modal-textarea" value={draft.query_description || draft.description || ""} onChange={(event) => setDraft({ ...draft, query_description: event.target.value, description: event.target.value })} />
          </label>
          <label className="wide">Classification clues
            <textarea className="modal-textarea" value={draft.classifier_description || ""} onChange={(event) => setDraft({ ...draft, classifier_description: event.target.value })} />
          </label>
          <label>Creators, one per line
            <textarea className="small-textarea" value={(draft.creators || []).join("\n")} onChange={(event) => setDraft({ ...draft, creators: splitLines(event.target.value) })} />
          </label>
          <label>Source types, one per line
            <textarea className="small-textarea" value={(draft.source_types || []).join("\n")} onChange={(event) => setDraft({ ...draft, source_types: splitLines(event.target.value) })} />
          </label>
        </div>
        <div className="management-actions">
          <button className="primary" disabled={!selected || !String(draft.series_id || draft.id || "").trim() || !draft.name.trim()} onClick={() => saveSeries()}>Save</button>
          <button className="danger" disabled={!selected} onClick={deleteSeries}>Delete</button>
        </div>
        {message && <div className="notice">{message}</div>}
        {error && <div className="error">{error}</div>}
      </section>
      {newDialogOpen && (
        <SeriesDialog
          title="New Series"
          draft={newDraft}
          setDraft={setNewDraft}
          onClose={() => setNewDialogOpen(false)}
          onSave={async () => {
            await saveSeries(newDraft);
            setNewDialogOpen(false);
          }}
        />
      )}
    </section>
  );
}

function SeriesDialog(props: {
  title: string;
  draft: SeriesDefinition;
  setDraft: (draft: SeriesDefinition) => void;
  onClose: () => void;
  onSave: () => void;
}) {
  const draft = props.draft;
  return (
    <div className="modal-backdrop" onClick={props.onClose}>
      <div className="modal-card wide-modal" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>{props.title}</span>
          <button className="mini-danger" onClick={props.onClose}>×</button>
        </div>
        <div className="form-grid modal-form-grid">
          <label>Series ID
            <input className="input" value={String(draft.series_id || draft.id || "")} onChange={(event) => props.setDraft({ ...draft, series_id: event.target.value })} placeholder="weekly_report" />
          </label>
          <label>Name
            <input className="input" value={draft.name || ""} onChange={(event) => props.setDraft({ ...draft, name: event.target.value })} placeholder="Weekly Report" />
          </label>
          <label>Organization
            <input className="input" value={draft.organization_name || ""} onChange={(event) => props.setDraft({ ...draft, organization_name: event.target.value })} placeholder="可选组织名" />
          </label>
          <label>Enabled
            <select className="input" value={draft.enabled === false ? "0" : "1"} onChange={(event) => props.setDraft({ ...draft, enabled: event.target.value === "1" })}>
              <option value="1">Enabled</option>
              <option value="0">Disabled</option>
            </select>
          </label>
          <label className="wide">Search description
            <textarea className="modal-textarea" value={draft.query_description || draft.description || ""} onChange={(event) => props.setDraft({ ...draft, query_description: event.target.value, description: event.target.value })} />
          </label>
          <label className="wide">Classification clues
            <textarea className="modal-textarea" value={draft.classifier_description || ""} onChange={(event) => props.setDraft({ ...draft, classifier_description: event.target.value })} />
          </label>
          <label>Creators, one per line
            <textarea className="small-textarea" value={(draft.creators || []).join("\n")} onChange={(event) => props.setDraft({ ...draft, creators: splitLines(event.target.value) })} />
          </label>
          <label>Source types, one per line
            <textarea className="small-textarea" value={(draft.source_types || []).join("\n")} onChange={(event) => props.setDraft({ ...draft, source_types: splitLines(event.target.value) })} />
          </label>
        </div>
        <div className="modal-actions padded">
          <button className="ghost" onClick={props.onClose}>Cancel</button>
          <button className="primary" disabled={!String(draft.series_id || draft.id || "").trim() || !draft.name.trim()} onClick={props.onSave}>Create</button>
        </div>
      </div>
    </div>
  );
}

function SettingsPage() {
  const [settings, setSettings] = useState<AppSetting[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [initialDrafts, setInitialDrafts] = useState<Record<string, string>>({});
  const [bilibiliStatus, setBilibiliStatus] = useState<BilibiliAuthStatus | null>(null);
  const [zsxqStatus, setZsxqStatus] = useState<ZsxqAuthStatus | null>(null);
  const [qrLogin, setQrLogin] = useState<BilibiliQrLogin | null>(null);
  const [qrStatus, setQrStatus] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    refreshSettings();
    refreshAuthStatuses();
  }, []);

  useEffect(() => {
    if (!qrLogin) return;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      try {
        const result = await api.pollBilibiliQrLogin(qrLogin.login_id);
        if (cancelled) return;
        setQrStatus(formatQrStatus(result.status));
        if (result.status === "succeeded") {
          setQrLogin(null);
          setMessage("Bilibili 已登录。");
          await refreshAuthStatuses();
        } else if (result.status === "expired") {
          setQrLogin(null);
          setError("Bilibili 二维码已过期，请重新生成。");
        }
      } catch (err) {
        if (!cancelled) setError(String(err));
      }
    }, 2500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [qrLogin]);

  async function refreshSettings() {
    try {
      const response = await api.settings();
      const nextDrafts = Object.fromEntries(response.settings.map((setting) => [setting.key, setting.value || ""]));
      setSettings(response.settings);
      setDrafts(nextDrafts);
      setInitialDrafts(nextDrafts);
      setError("");
    } catch (err) {
      setError(String(err));
    }
  }

  async function refreshAuthStatuses() {
    const [bilibili, zsxq] = await Promise.allSettled([api.bilibiliAuthStatus(), api.zsxqAuthStatus()]);
    if (bilibili.status === "fulfilled") setBilibiliStatus(bilibili.value);
    else setBilibiliStatus({ tool_available: false, cookie_present: false, required_cookie_keys_present: false, online_checked: false, logged_in: false, error: String(bilibili.reason) });
    if (zsxq.status === "fulfilled") setZsxqStatus(zsxq.value);
    else setZsxqStatus({ configured: false, valid: false, online_checked: false, error: String(zsxq.reason) });
  }

  async function startBilibiliLogin() {
    try {
      setError("");
      setQrStatus("等待扫码");
      const login = await api.startBilibiliQrLogin();
      setQrLogin(login);
    } catch (err) {
      setError(String(err));
    }
  }

  async function closeBilibiliLogin() {
    if (qrLogin) await api.cancelBilibiliQrLogin(qrLogin.login_id).catch(() => undefined);
    setQrLogin(null);
    setQrStatus("");
  }

  async function saveGroup(group: string, rows: AppSetting[]) {
    const changed = rows.filter((setting) => {
      const value = drafts[setting.key] || "";
      if (setting.is_secret) return Boolean(value.trim());
      return value !== (initialDrafts[setting.key] || "");
    });
    if (!changed.length) {
      setMessage(`${group} 没有需要保存的修改。`);
      setError("");
      return;
    }
    try {
      for (const setting of changed) {
        const value = drafts[setting.key] || "";
        await api.saveSetting(setting.key, value, setting.is_secret);
      }
      setMessage(`${group} 已保存 ${changed.length} 项，并重载运行时配置。`);
      await refreshSettings();
    } catch (err) {
      setError(String(err));
    }
  }

  const groups = useMemo(() => {
    const map = new Map<string, AppSetting[]>();
    for (const setting of settings) {
      if (setting.group === "Sources") continue;
      const rows = map.get(setting.group) || [];
      rows.push(setting);
      map.set(setting.group, rows);
    }
    return Array.from(map.entries());
  }, [settings]);
  const sourceSettings = useMemo(() => settings.filter((setting) => setting.group === "Sources"), [settings]);

  return (
    <section className="settings-workspace">
      <section className="panel settings-panel">
        <div className="panel-title">
          <span>Settings</span>
          <button className="ghost" onClick={() => { refreshSettings(); refreshAuthStatuses(); }}>Refresh</button>
        </div>
        <SourceAuthPanel
          bilibili={bilibiliStatus}
          zsxq={zsxqStatus}
          sourceSettings={sourceSettings}
          drafts={drafts}
          setDrafts={setDrafts}
          onRefresh={refreshAuthStatuses}
          onBilibiliLogin={startBilibiliLogin}
          onSaveBilibili={() => saveGroup("Bilibili", sourceSettings.filter((setting) => setting.key === "KB_BBDOWN_PATH"))}
          onSaveZsxq={() => saveGroup("知识星球", sourceSettings.filter((setting) => setting.key.startsWith("KB_ZSXQ_")))}
        />
        <div className="settings-grid">
          {groups.map(([group, rows]) => (
          <section className="settings-card" key={group}>
            <header>
              <div>
                <h2>{group}</h2>
              </div>
              <button className="primary compact" onClick={() => saveGroup(group, rows)}>Save {group}</button>
            </header>
            <SettingsFields rows={rows} drafts={drafts} setDrafts={setDrafts} />
          </section>
        ))}
        </div>
        {message && <div className="notice">{message}</div>}
        {error && <div className="error">{error}</div>}
      </section>
      {qrLogin && (
        <BilibiliQrDialog
          login={qrLogin}
          status={qrStatus}
          onClose={closeBilibiliLogin}
        />
      )}
    </section>
  );
}

function SourceAuthPanel({
  bilibili,
  zsxq,
  sourceSettings,
  drafts,
  setDrafts,
  onRefresh,
  onBilibiliLogin,
  onSaveBilibili,
  onSaveZsxq,
}: {
  bilibili: BilibiliAuthStatus | null;
  zsxq: ZsxqAuthStatus | null;
  sourceSettings: AppSetting[];
  drafts: Record<string, string>;
  setDrafts: (drafts: Record<string, string>) => void;
  onRefresh: () => void;
  onBilibiliLogin: () => void;
  onSaveBilibili: () => void;
  onSaveZsxq: () => void;
}) {
  const bilibiliRows = sourceSettings.filter((setting) => setting.key === "KB_BBDOWN_PATH");
  const zsxqRows = sourceSettings.filter((setting) => setting.key.startsWith("KB_ZSXQ_"));
  return (
    <section className="auth-grid">
      <article className="auth-card">
        <header>
          <div>
            <h2>Bilibili</h2>
            <p>{bilibili?.uname || bilibili?.mid || "BBDown cookie"}</p>
          </div>
          <StatusPill ok={Boolean(bilibili?.logged_in)} text={bilibili?.logged_in ? "已登录" : "需登录"} />
        </header>
        <dl>
          <div><dt>Cookie</dt><dd>{bilibili?.cookie_present ? "已找到" : "缺失"}</dd></div>
          <div><dt>过期时间</dt><dd>{bilibili?.expires_at ? formatDateTime(bilibili.expires_at) : "未知"}</dd></div>
        </dl>
        <SettingsFields rows={bilibiliRows} drafts={drafts} setDrafts={setDrafts} compact />
        {bilibili?.error && <p className="auth-error">{bilibili.error}</p>}
        <div className="auth-actions">
          <button className="secondary" onClick={onRefresh}>检测</button>
          <button className="primary compact" onClick={onBilibiliLogin}>扫码登录</button>
          <button className="primary compact" onClick={onSaveBilibili}>保存配置</button>
        </div>
      </article>
      <article className="auth-card">
        <header>
          <div>
            <h2>知识星球</h2>
            <p>{zsxq?.configured ? "Access token" : "未配置 token"}</p>
          </div>
          <StatusPill ok={Boolean(zsxq?.valid)} text={zsxq?.valid ? "有效" : "无效"} />
        </header>
        <dl>
          <div><dt>配置</dt><dd>{zsxq?.configured ? "已配置" : "未配置"}</dd></div>
          <div><dt>可见星球</dt><dd>{zsxq?.groups_count ?? "未知"}</dd></div>
        </dl>
        <SettingsFields rows={zsxqRows} drafts={drafts} setDrafts={setDrafts} compact />
        {zsxq?.error && <p className="auth-error">{zsxq.error}</p>}
        <div className="auth-actions">
          <button className="secondary" onClick={onRefresh}>检测</button>
          <button className="primary compact" onClick={onSaveZsxq}>保存配置</button>
        </div>
      </article>
    </section>
  );
}

function SettingsFields({
  rows,
  drafts,
  setDrafts,
  compact = false,
}: {
  rows: AppSetting[];
  drafts: Record<string, string>;
  setDrafts: (drafts: Record<string, string>) => void;
  compact?: boolean;
}) {
  return (
    <div className={compact ? "settings-fields compact" : "settings-fields"}>
      {rows.map((setting) => (
        <label className="setting-field" key={setting.key}>
          <span className="setting-label">
            <strong>{setting.label}</strong>
          </span>
          {setting.is_secret && setting.has_value && (
            <span className="masked-secret" aria-label={`${setting.label} is configured`}>
              {formatMaskedSecret(setting.masked_value)}
            </span>
          )}
          <input
            className="input"
            type={setting.is_secret ? "password" : "text"}
            value={drafts[setting.key] || ""}
            placeholder={setting.is_secret ? (setting.has_value ? "输入新值以更新" : "未配置") : ""}
            onChange={(event) => setDrafts({ ...drafts, [setting.key]: event.target.value })}
          />
        </label>
      ))}
    </div>
  );
}

function StatusPill({ ok, text }: { ok: boolean; text: string }) {
  return <span className={`status-pill ${ok ? "ok" : "warn"}`}>{text}</span>;
}

function BilibiliQrDialog({ login, status, onClose }: { login: BilibiliQrLogin; status: string; onClose: () => void }) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card qr-modal" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>Bilibili 登录</span>
          <button className="mini-danger" onClick={onClose}>×</button>
        </div>
        <div className="qr-login-body">
          {login.qrcode_data_url ? (
            <img src={login.qrcode_data_url} alt="Bilibili login QR code" />
          ) : (
            <a href={login.qrcode_url} target="_blank" rel="noreferrer">打开登录链接</a>
          )}
          <strong>{status || "等待扫码"}</strong>
          <span>使用 Bilibili 手机端扫码并确认登录。</span>
        </div>
      </div>
    </div>
  );
}

function formatMaskedSecret(maskedValue: string) {
  const suffix = String(maskedValue || "").match(/([A-Za-z0-9_-]{4})$/)?.[1] || "";
  return suffix ? `••••••••••••••••••••${suffix}` : "••••••••";
}

function AddJobsView({ jobs }: { jobs: AddJob[] }) {
  if (!jobs.length) {
    return <EmptyState text="暂无任务" />;
  }
  return (
    <div className="job-list">
      {jobs.slice(0, 8).map((job) => (
        <article key={job.job_id} className={`job-card ${job.status}`}>
          <header>
            <div>
              <strong>{job.status}</strong>
              <span>{job.current_target_index || 0}/{job.targets.length} · {formatDate(job.created_at)}</span>
            </div>
            <small>{job.job_id.slice(0, 8)}</small>
          </header>
          <p>{job.current_target || job.targets[0]}</p>
          <div className="step-row">
            {(job.steps || []).slice(-8).map((step, index) => (
              <span key={`${step.name}-${index}`} className={`step-pill ${step.status}`}>{step.name}</span>
            ))}
          </div>
          {!!job.errors?.length && <div className="error">{job.errors.map((error) => `${error.target}: ${error.error}`).join("\n")}</div>}
          <details className="job-logs">
            <summary>Logs</summary>
            <pre>{(job.logs || []).slice(-40).join("\n")}</pre>
          </details>
          {!!job.results?.length && (
            <details className="job-logs">
              <summary>Results</summary>
              <JsonBlock data={job.results} />
            </details>
          )}
        </article>
      ))}
    </div>
  );
}

function Badge({ children, tone }: { children: React.ReactNode; tone?: "good" | "warn" | "danger" }) {
  return <span className={`badge ${tone || ""}`}>{children}</span>;
}

function AnswerView({ result }: { result: AskResult }) {
  const exportRef = useRef<HTMLDivElement | null>(null);
  const title = `Answer - ${result.query}`;
  return (
    <div className="answer-layout">
      <ExportActions
        label="Export answer"
        filename={title}
        targetRef={exportRef}
      />
      <div className="answer-export-surface export-surface" ref={exportRef}>
        <header className="export-header">
          <span>Answer</span>
          <h2>{result.query}</h2>
        </header>
        <div className="answer-markdown">
          <MarkdownContent>{result.answer_markdown || "No answer."}</MarkdownContent>
        </div>
        {!!result.citations?.length && (
          <section className="export-citations">
            <h3>Sources</h3>
            <ol>
              {result.citations.map((citation) => (
                <li key={citation.id}>
                  <strong>{citation.title}</strong>
                  <span>{citation.creator} · {formatDate(citation.published_at)} · Card {citation.card_index ?? "-"}</span>
                  {citation.topic && <em>{citation.topic}</em>}
                </li>
              ))}
            </ol>
          </section>
        )}
      </div>
    </div>
  );
}

function ExportActions({
  label,
  filename,
  targetRef,
}: {
  label: string;
  filename: string;
  targetRef: React.RefObject<HTMLElement | null>;
}) {
  const [busy, setBusy] = useState<"png" | "pdf" | null>(null);
  async function exportPng() {
    setBusy("png");
    try {
      await exportElementAsPng(targetRef.current, filename);
    } finally {
      setBusy(null);
    }
  }
  function exportPdf() {
    setBusy("pdf");
    try {
      exportElementAsPdf(targetRef.current, filename);
    } finally {
      window.setTimeout(() => setBusy(null), 400);
    }
  }
  return (
    <div className="export-actions no-export" aria-label={label}>
      <span>{label}</span>
      <button className="ghost" disabled={!!busy} onClick={exportPng}>{busy === "png" ? "Exporting..." : "PNG"}</button>
      <button className="ghost" disabled={!!busy} onClick={exportPdf}>{busy === "pdf" ? "Opening..." : "PDF"}</button>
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
            <button className="evidence-item-open" onClick={() => onOpenCitation({ ...group.item, card_index: null })}>
              <strong>{group.item.title}</strong>
              <span>{group.item.creator} · {formatDate(group.item.published_at)}</span>
            </button>
          </header>
          <div className="evidence-card-list">
            {group.cards.map((citation) => (
              <button key={citation.id} className="evidence-card" onClick={() => onOpenCitation(citation)}>
                <span className="evidence-id">{citation.id}</span>
                <span className="card-label">Card {citation.card_index}</span>
                <strong>{citation.topic}</strong>
                {citation.summary && <span className="evidence-summary">{citation.summary}</span>}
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
  const exportRef = useRef<HTMLDivElement | null>(null);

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
      <ExportActions
        label="Export note"
        filename={note.canonical_title || detail.item.title || detail.item.item_id}
        targetRef={exportRef}
      />
      <div className="note-export-surface export-surface" ref={exportRef}>
        <div className="note-header export-header">
          <span>Normalized note</span>
          <h2>{note.canonical_title || detail.item.title}</h2>
          <p>{detail.item.creator} · {formatDate(detail.item.published_at)} · {detail.item.source_type_label || detail.item.source_type}</p>
          <div className="badges">
            <Badge>{note.source_shape || "unknown shape"}</Badge>
            <Badge>{note.coverage_density || "unknown density"}</Badge>
            {(note.organizations || []).map((org) => <Badge key={org}>{org}</Badge>)}
            {(note.series || []).map((series) => <Badge key={series.id || series.name}>{series.name || series.id}</Badge>)}
          </div>
        </div>
        <section className="note-section">
          <h3>Description</h3>
          <p><InlineMarkdown>{note.doc_description || "No description."}</InlineMarkdown></p>
        </section>
        <section className="note-section">
          <h3>Summary</h3>
          <p><InlineMarkdown>{note.doc_summary || "No summary."}</InlineMarkdown></p>
        </section>
        {!!(note.topic_cards || []).length && (
          <nav className="card-nav no-export" aria-label="Topic cards">
            <span>Cards</span>
            <div>
              {(note.topic_cards || []).map((card, index) => {
                const cardIndex = index + 1;
                return (
                  <button
                    key={`${card.topic}-${index}`}
                    className={selectedCardIndex === cardIndex ? "active" : ""}
                    onClick={() => cardRefs.current[cardIndex]?.scrollIntoView({ behavior: "smooth", block: "center" })}
                  >
                    <strong>{cardIndex}</strong>
                    <span>{card.topic}</span>
                  </button>
                );
              })}
            </div>
          </nav>
        )}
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
        <div className="note-tail">
          <TermCloud title="Canonical terms" terms={note.canonical_terms || []} />
        </div>
      </div>
      {detail.visual_enhanced_report && note.schema_version !== 3 && (
        <VisualEnhancedPanel
          report={detail.visual_enhanced_report}
          cost={detail.visual_enhanced_cost}
        />
      )}
      {(detail.normalize_stage_runs?.length || detail.visual_enhanced_cost) && (
        <NormalizeDiagnosticsPanel
          stageRuns={detail.normalize_stage_runs || []}
          visualCost={detail.visual_enhanced_cost}
        />
      )}
    </div>
  );
}

function VisualEnhancedPanel({ report, cost }: { report: string; cost: VisualEnhancedCost | null }) {
  return (
    <details className="visual-enhanced-panel">
      <summary>
        <span>Visual-enhanced report</span>
        <small>Experimental ASR + visual evidence report, not part of the indexed topic cards.</small>
      </summary>
      <div className="markdown-body visual-report-markdown">
        <MarkdownContent>{report}</MarkdownContent>
      </div>
      {cost && (
        <details className="visual-source-notes">
          <summary>Token usage</summary>
          <VisualCostSummary cost={cost} />
        </details>
      )}
    </details>
  );
}

function NormalizeDiagnosticsPanel({
  stageRuns,
  visualCost,
}: {
  stageRuns: NormalizeStageRun[];
  visualCost: VisualEnhancedCost | null;
}) {
  return (
    <details className="visual-source-notes visual-diagnostics-panel">
      <summary>Token usage</summary>
      {!!stageRuns.length && <NormalizeStageRunSummary runs={stageRuns} />}
      {visualCost && <VisualCostSummary cost={visualCost} />}
    </details>
  );
}

function MarkdownContent({ children }: { children: string }) {
  const blocks = splitMarkdownTables(children || "");
  return (
    <>
      {blocks.map((block, index) => {
        if (block.type === "table") {
          const [header, ...body] = block.rows;
          return (
            <div className="markdown-table-wrap" key={`table-${index}`}>
              <table>
                {block.caption && <caption>{block.caption}</caption>}
                <thead>
                  <tr>{header.map((cell, cellIndex) => <th key={cellIndex}><InlineMarkdown>{cell}</InlineMarkdown></th>)}</tr>
                </thead>
                <tbody>
                  {body.map((row, rowIndex) => (
                    <tr key={rowIndex}>{row.map((cell, cellIndex) => <td key={cellIndex}><InlineMarkdown>{cell}</InlineMarkdown></td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        return (
          <div className="markdown-body">
            <ReactMarkdown>{block.text}</ReactMarkdown>
          </div>
        );
      })}
    </>
  );
}

function InlineMarkdown({ children }: { children: string }) {
  return <ReactMarkdown components={{ p: ({ children }) => <>{children}</> }}>{children}</ReactMarkdown>;
}

type MarkdownTableBlock = { type: "table"; rows: string[][]; caption?: string };
type MarkdownTextBlock = { type: "markdown"; text: string };
type MarkdownBlock = MarkdownTableBlock | MarkdownTextBlock;

function splitMarkdownTables(text: string): MarkdownBlock[] {
  const lines = text.split(/\r?\n/);
  const blocks: MarkdownBlock[] = [];
  let markdownLines: string[] = [];

  function flushMarkdown() {
    const value = markdownLines.join("\n").trim();
    if (value) blocks.push({ type: "markdown", text: value });
    markdownLines = [];
  }

  for (let index = 0; index < lines.length; index += 1) {
    if (isMarkdownTableStart(lines, index)) {
      const caption = extractTrailingTableCaption(markdownLines);
      flushMarkdown();
      const rows = [parseMarkdownTableRow(lines[index])];
      index += 2;
      while (index < lines.length && looksLikeMarkdownTableRow(lines[index]) && !isMarkdownTableSeparator(lines[index])) {
        rows.push(parseMarkdownTableRow(lines[index]));
        index += 1;
      }
      index -= 1;
      blocks.push({ type: "table", rows: normalizeTableRows(rows), caption });
      continue;
    }
    markdownLines.push(lines[index]);
  }
  flushMarkdown();
  return blocks;
}

function extractTrailingTableCaption(markdownLines: string[]) {
  while (markdownLines.length && !markdownLines[markdownLines.length - 1].trim()) {
    markdownLines.pop();
  }
  const last = markdownLines[markdownLines.length - 1] || "";
  const match = last.match(/^#{4,6}\s+(.+?)\s*$/);
  if (!match) return undefined;
  markdownLines.pop();
  return match[1].trim();
}

function isMarkdownTableStart(lines: string[], index: number) {
  return looksLikeMarkdownTableRow(lines[index]) && isMarkdownTableSeparator(lines[index + 1] || "");
}

function looksLikeMarkdownTableRow(line: string) {
  return line.includes("|") && parseMarkdownTableRow(line).length >= 2;
}

function isMarkdownTableSeparator(line: string) {
  const cells = parseMarkdownTableRow(line);
  return cells.length >= 2 && cells.every((cell) => /^:?-{3,}:?$/.test(cell.replace(/\s+/g, "")));
}

function parseMarkdownTableRow(line: string) {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.replace(/\\\|/g, "|").trim());
}

function normalizeTableRows(rows: string[][]) {
  const width = Math.max(...rows.map((row) => row.length));
  return rows.map((row) => {
    const next = [...row];
    while (next.length < width) next.push("");
    return next;
  });
}

function VisualCostSummary({ cost }: { cost: VisualEnhancedCost }) {
  const stages = buildVisualCostStages(cost);
  return (
    <div className="visual-cost-card">
      <div className="cost-total">
        <span>Total tokens</span>
        <strong>{formatNumber(cost.total?.total_tokens)}</strong>
        <small>
          input {formatNumber(cost.total?.prompt_tokens)} · output {formatNumber(cost.total?.completion_tokens)}
        </small>
      </div>
      <div className="cost-stage-grid">
        {stages.map((stage) => (
          <div className="cost-stage" key={stage.stage}>
            <strong>{formatStageName(stage.stage)}</strong>
            <span>{stage.model}</span>
            <small>
              {formatNumber(stage.usage?.prompt_tokens)} in · {formatNumber(stage.usage?.completion_tokens)} out
            </small>
          </div>
        ))}
      </div>
    </div>
  );
}

function NormalizeStageRunSummary({ runs }: { runs: NormalizeStageRun[] }) {
  const succeeded = runs.filter((run) => run.status === "succeeded");
  const total = sumUsages(succeeded.map((run) => run.usage_json || {}));
  return (
    <div className="visual-cost-card">
      <div className="cost-total">
        <span>Normalize tokens</span>
        <strong>{formatNumber(total.total_tokens)}</strong>
        <small>
          input {formatNumber(total.prompt_tokens)} · output {formatNumber(total.completion_tokens)}
        </small>
      </div>
      <div className="cost-stage-grid">
        {runs.slice(0, 12).map((run) => (
          <div className={`cost-stage ${run.status}`} key={`${run.stage}-${run.updated_at || ""}`}>
            <strong>{formatStageName(run.stage)}</strong>
            <span>{run.model} · {run.status}</span>
            <small>
              {formatNumber(run.usage_json?.prompt_tokens)} in · {formatNumber(run.usage_json?.completion_tokens)} out
            </small>
            {run.error_text && <small>{run.error_text}</small>}
          </div>
        ))}
      </div>
    </div>
  );
}

function TopicCardView({ card, index, selected, refCallback }: { card: TopicCard; index: number; selected: boolean; refCallback: (element: HTMLElement | null) => void }) {
  return (
    <article ref={refCallback} className={`topic-card ${selected ? "selected" : ""}`}>
      <div className="topic-index">{index}</div>
      <h3>{card.topic}</h3>
      <div className="badges">{(card.types || []).map((type) => <Badge key={type}>{type}</Badge>)}</div>
      <p className="card-summary"><InlineMarkdown>{card.summary}</InlineMarkdown></p>
      {!!(card.details || []).length && (
        <section className="card-detail-block">
          <h4>Details</h4>
          <ul>
            {(card.details || []).map((detail) => <li key={detail}><InlineMarkdown>{detail}</InlineMarkdown></li>)}
          </ul>
        </section>
      )}
      {!!(card.tables || []).length && (
        <section className="card-detail-block card-table-block">
          <CardTables tables={card.tables || []} />
        </section>
      )}
      <TermCloud title="Terms" terms={[...(card.canonical_terms || []), ...(card.surface_terms || [])]} compact hideTitle />
    </article>
  );
}

function CardTables({ tables }: { tables: NonNullable<TopicCard["tables"]> }) {
  return (
    <div className="card-table-stack">
      {tables.map((table, tableIndex) => {
        const columns = table.columns || [];
        const rows = table.rows || [];
        if (!columns.length || !rows.length) return null;
        return (
          <div className="markdown-table-wrap" key={`${table.title || "table"}-${tableIndex}`}>
            <table>
              {table.title && <caption>{table.title}</caption>}
              <thead>
                <tr>{columns.map((column, columnIndex) => <th key={columnIndex}><InlineMarkdown>{column}</InlineMarkdown></th>)}</tr>
              </thead>
              <tbody>
                {rows.map((row, rowIndex) => (
                  <tr key={rowIndex}>{row.map((cell, cellIndex) => <td key={cellIndex}><InlineMarkdown>{cell}</InlineMarkdown></td>)}</tr>
                ))}
              </tbody>
            </table>
            {table.notes && <p className="table-note"><InlineMarkdown>{table.notes}</InlineMarkdown></p>}
          </div>
        );
      })}
    </div>
  );
}

function TermCloud({ title, terms, compact, hideTitle }: { title: string; terms: string[]; compact?: boolean; hideTitle?: boolean }) {
  if (!terms.length) return null;
  return (
    <section className={compact ? "term-cloud compact" : "term-cloud"}>
      {!hideTitle && <h3>{title}</h3>}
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

function pageFromHash(): Page {
  const value = window.location.hash.replace(/^#/, "");
  return value === "library" || value === "add" || value === "ask" || value === "series" || value === "settings" ? value : "ask";
}

function navigatePage(page: Page) {
  if (window.location.hash !== `#${page}`) {
    window.location.hash = page;
  }
}

function plainText(markdown: string) {
  return markdown.replace(/[#*_`>|[\]()]/g, " ").replace(/\s+/g, " ").trim();
}

function formatDate(value: string) {
  if (!value) return "no date";
  return value.slice(0, 10);
}

function formatDateTime(value: string) {
  if (!value) return "no time";
  return value.replace("T", " ").slice(0, 16);
}

function formatQrStatus(value: string) {
  const labels: Record<string, string> = {
    waiting_scan: "等待扫码",
    waiting_confirm: "等待确认",
    succeeded: "登录成功",
    expired: "二维码已过期",
    unknown: "未知状态",
  };
  return labels[value] || value;
}

function formatScore(value: unknown) {
  const number = Number(value || 0);
  return Number.isFinite(number) ? number.toFixed(3) : "-";
}

function formatNumber(value: unknown) {
  const number = Number(value || 0);
  return Number.isFinite(number) ? new Intl.NumberFormat("zh-CN").format(number) : "-";
}

function sumUsages(usages: TokenUsage[]) {
  return usages.reduce<TokenUsage>(
    (total, usage) => ({
      prompt_tokens: Number(total.prompt_tokens || 0) + Number(usage.prompt_tokens || 0),
      completion_tokens: Number(total.completion_tokens || 0) + Number(usage.completion_tokens || 0),
      total_tokens: Number(total.total_tokens || 0) + Number(usage.total_tokens || 0),
    }),
    { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
  );
}

function formatStageName(value: string) {
  return value
    .replace("stage1_text", "Text extraction")
    .replace("stage2_merge", "Second-pass merge")
    .replace("visual_frame_selection", "Frame selection")
    .replace("visual_select", "Frame selection")
    .replace("visual_recognition", "Vision extraction")
    .replace("visual_recognize", "Vision extraction")
    .replace("visual_frame_recognition", "Vision extraction")
    .replace("visual_enhanced_merge", "Second-pass merge");
}

function buildVisualCostStages(cost: VisualEnhancedCost) {
  if (cost.stages?.length) return cost.stages;
  const stages: NonNullable<VisualEnhancedCost["stages"]> = [];
  if (cost.frame_selection) {
    stages.push({
      stage: "visual_frame_selection",
      model: cost.frame_selection.model || "unknown model",
      usage: cost.frame_selection.usage,
    });
  }
  if (cost.vision) {
    stages.push({
      stage: "visual_recognition",
      model: cost.vision.model || "unknown model",
      usage: cost.vision.usage,
    });
  }
  return stages;
}

function seriesId(row: SeriesDefinition) {
  return String(row.series_id || row.id || "");
}

function normalizeSeriesDraft(row: SeriesDefinition): SeriesDefinition {
  return {
    ...row,
    series_id: seriesId(row),
    query_description: row.query_description || row.description || "",
    description: row.query_description || row.description || "",
    classifier_description: row.classifier_description || "",
    organization_name: row.organization_name || "",
    creators: row.creators || [],
    source_types: row.source_types || [],
    enabled: row.enabled !== false
  };
}

function splitLines(value: string) {
  return value
    .split(/\r?\n/)
    .map((part) => part.trim())
    .filter(Boolean);
}

function isTencentMeetingCurl(value: string) {
  const text = value.trim();
  return /^curl\s+/i.test(text) && (text.includes("meeting.tencent.com") || text.includes(".cos.meeting.tencent.com/") || text.includes("TM-"));
}

function hasTencentMeetingMetadata(metadata: AddTargetMetadata | undefined) {
  return Boolean(metadata && (metadata.display_title || metadata.author_name || metadata.organization_name));
}

function extractTencentMeetingFilename(value: string) {
  const match = value.match(/TM-\d{14}-\d+-recording-\d+(?:_[A-Za-z0-9_-]+)?\.mp4/i);
  return match ? match[0] : "";
}

function loadLibrarySplitPercent() {
  const raw = window.localStorage.getItem("pkb.librarySplitPercent");
  const value = Number(raw);
  if (Number.isFinite(value) && value >= 30 && value <= 78) {
    return value;
  }
  return 67;
}

function loadTheme(): "light" | "dark" {
  const stored = window.localStorage.getItem("pkb.theme");
  if (stored === "light" || stored === "dark") return stored;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

createRoot(document.getElementById("root")!).render(<App />);
