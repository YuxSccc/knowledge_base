import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import ReactMarkdown from "react-markdown";
import { api } from "./api";
import { exportElementAsJpeg, exportElementAsMobileJpeg, exportElementAsPdf } from "./exporting";
import type {
  AddJob,
  AddPreset,
  AddTargetMetadata,
  AppSetting,
  AskResult,
  BilibiliAuthStatus,
  BilibiliQrLogin,
  Citation,
  HistoryEntry,
  ItemDetail,
  ItemSummary,
  NormalizeStageRun,
  Page,
  RetrievalStageHit,
  SeriesDefinition,
  TokenUsage,
  TopicCard,
  VisualEnhancedCost,
  ZsxqAuthStatus,
} from "./types";
import "./styles.css";

const QWEN_MODELS = ["qwen3.8-flash", "qwen3.7-flash", "qwen3.7-plus"];
const GPT_MODELS = ["gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.2-astra"];
const LLM_API_MODEL_KEYS = [
  "KB_LLM_MODEL",
  "KB_ANSWER_MODEL",
  "KB_VISUAL_FRAME_SELECTION_MODEL",
  "KB_VISUAL_VISION_MODEL",
];

const SETTING_SUGGESTIONS: Record<string, string[]> = {
  KB_LLM_BASE_URL: [
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://api.openai.com/v1",
  ],
  KB_LLM_TEMPERATURE: ["0", "0.1", "0.2"],
  KB_LLM_TIMEOUT_SECONDS: ["600", "900", "1200"],
  KB_ANSWER_BACKEND: ["openai_compatible", "codex_subagent"],
  KB_ANSWER_TEMPERATURE: ["0", "0.1", "0.2"],
  KB_ANSWER_TIMEOUT_SECONDS: ["180", "600", "900"],
  KB_ANSWER_MAX_ITEMS: ["4", "6", "8"],
  KB_ANSWER_MAX_CARDS_PER_ITEM: ["3", "6", "12"],
  KB_NORMALIZE_BACKEND: ["openai_compatible", "codex_subagent"],
  KB_CODEX_BIN: ["codex"],
  KB_CODEX_MODEL: GPT_MODELS,
  KB_CODEX_REASONING_EFFORT: ["medium", "high", "xhigh"],
  KB_CODEX_WORKERS: ["8", "4", "1"],
  KB_EMBEDDING_BASE_URL: [
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://api.openai.com/v1",
  ],
  KB_EMBEDDING_MODEL: ["text-embedding-v4", "text-embedding-3-large", "text-embedding-3-small"],
  KB_EMBEDDING_DIMENSION: ["1024", "1536", "2048"],
  KB_RERANK_MODEL: ["qwen3-rerank"],
  KB_RERANK_TOP_N: ["20", "30", "50"],
  KB_ES_URL: ["http://127.0.0.1:9200"],
  KB_ES_INDEX: ["personal_kb_topic_cards"],
  KB_ES_TEXT_ANALYZER: ["smartcn", "standard"],
  KB_ASR_MODEL: ["turbo", "large-v3", "large-v3-turbo"],
  KB_ASR_DEVICE: ["cuda", "cpu"],
  KB_ASR_COMPUTE_TYPE: ["float16", "int8_float16", "int8", "float32"],
  KB_VISUAL_MAX_FRAMES_PER_HOUR: ["150", "180", "200"],
  KB_VISUAL_MAX_FRAMES_PER_MINUTE: ["5", "6", "7"],
};

function settingSuggestions(key: string, baseUrl: string) {
  if (!LLM_API_MODEL_KEYS.includes(key)) return SETTING_SUGGESTIONS[key] || [];
  if (baseUrl.startsWith("https://dashscope.aliyuncs.com/")) return QWEN_MODELS;
  if (baseUrl.startsWith("https://api.openai.com/")) return GPT_MODELS;
  return [...QWEN_MODELS, ...GPT_MODELS];
}

function usesCodexAnswerModel(key: string, drafts: Record<string, string>) {
  return key === "KB_ANSWER_MODEL" && drafts.KB_ANSWER_BACKEND === "codex_subagent";
}

const SETTINGS_GROUP_ORDER = [
  "LLM",
  "Answer",
  "Normalize",
  "Embedding",
  "Rerank",
  "Elasticsearch",
  "ASR",
  "Visual",
];

type ConfirmRequest = {
  title: string;
  body?: string;
  confirmLabel?: string;
  tone?: "default" | "danger";
  resolve: (confirmed: boolean) => void;
};

function App() {
  const [page, setPage] = useState<Page>(() => pageFromHash());
  const [theme, setTheme] = useState<"light" | "dark">(() => loadTheme());
  const [items, setItems] = useState<ItemSummary[]>([]);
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
  const [confirmRequest, setConfirmRequest] = useState<ConfirmRequest | null>(null);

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
    const confirmed = await confirmAction({
      title: "Delete item?",
      body: "这会删除本地 item、normalized note 和 ES 索引。",
      confirmLabel: "Delete",
      tone: "danger",
    });
    if (!confirmed) return;
    await api.deleteItem(itemId);
    if (libraryItemId === itemId) {
      setLibraryItemId(null);
      setLibraryItem(null);
    }
    await refreshItems();
  }

  function confirmAction(options: Omit<ConfirmRequest, "resolve">) {
    return new Promise<boolean>((resolve) => {
      setConfirmRequest({ ...options, resolve });
    });
  }

  function closeConfirm(confirmed: boolean) {
    if (!confirmRequest) return;
    confirmRequest.resolve(confirmed);
    setConfirmRequest(null);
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
          <span className="brand-mark-shell" aria-hidden="true">
            <img className="brand-mark" src="/logo.png" alt="" />
          </span>
          <div>
            <h1>Knowledge Base</h1>
            <p className="eyebrow">Research Console</p>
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

      {page === "add" && <AddPage refreshItems={refreshItems} confirmAction={confirmAction} />}
      {page === "series" && <SeriesPage refreshItems={refreshItems} items={items} confirmAction={confirmAction} />}
      {page === "settings" && <SettingsPage />}
      {confirmRequest && <ConfirmDialog request={confirmRequest} onClose={closeConfirm} />}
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

function AddPage({
  refreshItems,
  confirmAction,
}: {
  refreshItems: () => void;
  confirmAction: (options: Omit<ConfirmRequest, "resolve">) => Promise<boolean>;
}) {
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
  const [fileMetadataDialog, setFileMetadataDialog] = useState<{ files: File[] } | null>(null);
  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [fileUploadMessage, setFileUploadMessage] = useState("");
  const [error, setError] = useState("");
  const [presetError, setPresetError] = useState("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);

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

  function uploadFiles(files: File[]) {
    const supported = files.filter(isSupportedLocalUploadFile);
    if (!supported.length) {
      setError("只支持 PDF、Markdown、TXT 和常见视频文件。");
      return;
    }
    setError("");
    setFileMetadataDialog({ files: supported });
  }

  async function submitFileUpload(files: File[], metadata: AddTargetMetadata) {
    setFileUploadMessage(`Uploading ${files.length} file${files.length > 1 ? "s" : ""}...`);
    try {
      await api.createAddFileJob(files, metadata);
      setFileMetadataDialog(null);
      setFileUploadMessage(`${files.length} 个文件已进入 Add pipeline。`);
      await refreshJobs();
    } catch (err) {
      setFileUploadMessage("");
      setError(String(err));
    }
  }

  function handleDrop(event: React.DragEvent<HTMLElement>) {
    event.preventDefault();
    setIsDraggingFile(false);
    const files = Array.from(event.dataTransfer.files || []);
    if (files.length) uploadFiles(files);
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
    const confirmed = await confirmAction({
      title: "Delete preset?",
      body: "删除后不会影响已经导入的 item。",
      confirmLabel: "Delete",
      tone: "danger",
    });
    if (!confirmed) return;
    try {
      await api.deletePreset(presetId);
      await refreshPresets();
    } catch (err) {
      setPresetError(String(err));
    }
  }

  async function runPreset(preset: AddPreset) {
    const confirmed = await confirmAction({
      title: `Run ${preset.label}?`,
      body: "该来源会进入 Add pipeline，后台按队列执行。",
      confirmLabel: "Run",
    });
    if (!confirmed) return;
    submit([preset.target]);
  }

  async function cancelJob(jobId: string) {
    try {
      await api.cancelAddJob(jobId);
      await refreshJobs();
    } catch (err) {
      setError(String(err));
    }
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
          <div
            className={`file-drop-zone ${isDraggingFile ? "active" : ""}`}
            onDragEnter={(event) => {
              event.preventDefault();
              setIsDraggingFile(true);
            }}
            onDragOver={(event) => event.preventDefault()}
            onDragLeave={() => setIsDraggingFile(false)}
            onDrop={handleDrop}
          >
            <div>
              <strong>Drop files here</strong>
              <span>文档或视频会上传后进入 Add pipeline。</span>
            </div>
            <button className="secondary compact" onClick={() => fileInputRef.current?.click()}>Choose files</button>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".pdf,.md,.markdown,.txt,.mp4,.mkv,.mov,.m4v,.webm,.avi,video/*"
              hidden
              onChange={(event) => {
                const files = Array.from(event.target.files || []);
                event.target.value = "";
                if (files.length) uploadFiles(files);
              }}
            />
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
            <button className="primary" disabled={!targets.some((value) => value.trim())} onClick={() => submit()}>
              Add
            </button>
          </div>
          {error && <div className="error">{error}</div>}
          {presetError && <div className="error">{presetError}</div>}
          {fileUploadMessage && <div className="notice">{fileUploadMessage}</div>}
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
          <AddJobsView jobs={jobs} onCancel={cancelJob} />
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
        {fileMetadataDialog && (
          <FileMetadataDialog
            files={fileMetadataDialog.files}
            onCancel={() => setFileMetadataDialog(null)}
            onSave={(metadata) => submitFileUpload(fileMetadataDialog.files, metadata)}
          />
        )}
      </div>
    </section>
  );
}

function FileMetadataDialog(props: {
  files: File[];
  onCancel: () => void;
  onSave: (metadata: AddTargetMetadata) => void;
}) {
  const [displayTitle, setDisplayTitle] = useState("");
  const containsVideo = props.files.some(isLocalVideoUploadFile);
  const canUseParsedTitle = !containsVideo;
  const [titleMode, setTitleMode] = useState<"parsed" | "manual" | "filename" | "normalize">(
    () => canUseParsedTitle ? "parsed" : "filename"
  );
  const [organizationName, setOrganizationName] = useState("");
  const [authorName, setAuthorName] = useState("");
  const isSingleFile = props.files.length === 1;
  const filenameTitle = isSingleFile ? fileStem(props.files[0].name) : "";
  const titleInputValue = titleMode === "filename" ? filenameTitle : titleMode === "manual" ? displayTitle : "";
  const titleInputPlaceholder = titleMode === "filename"
    ? "使用文件名"
    : titleMode === "normalize"
      ? "Normalize 后使用模型生成的标题"
      : titleMode === "parsed"
        ? "使用 PDF / Markdown 内部标题"
        : "输入标题";
  return (
    <div className="modal-backdrop" onClick={props.onCancel}>
      <div className="modal-card" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>文件信息</span>
          <button className="mini-danger" onClick={props.onCancel}>×</button>
        </div>
        <div className="modal-body">
          <p className="modal-help file-modal-help">
            {props.files.length} 个文件会使用上传时间作为发布时间。
            {canUseParsedTitle
              ? "标题可用文档内标题、文件名、手动输入或 Normalize 后标题。"
              : "视频默认使用文件名，也可手动填写或在 Normalize 后使用模型标题。"}
          </p>
          <div className="upload-file-list">
            {props.files.slice(0, 5).map((file) => <span key={`${file.name}-${file.size}`}>{file.name}</span>)}
            {props.files.length > 5 && <span>还有 {props.files.length - 5} 个文件</span>}
          </div>
          <label>标题来源
            <div className="segmented-control">
              {canUseParsedTitle && <button className={titleMode === "parsed" ? "active" : ""} onClick={() => setTitleMode("parsed")} type="button">文档标题</button>}
              <button className={titleMode === "filename" ? "active" : ""} onClick={() => setTitleMode("filename")} type="button">文件名</button>
              <button className={titleMode === "normalize" ? "active" : ""} onClick={() => setTitleMode("normalize")} type="button">Normalize 标题</button>
              {isSingleFile && <button className={titleMode === "manual" ? "active" : ""} onClick={() => setTitleMode("manual")} type="button">手动填写</button>}
            </div>
          </label>
          {isSingleFile && (
            <label>标题
              <input
                className="input"
                value={titleInputValue}
                onChange={(event) => setDisplayTitle(event.target.value)}
                placeholder={titleInputPlaceholder}
                disabled={titleMode !== "manual"}
              />
            </label>
          )}
          <label>作者 / 机构作者
            <input
              className="input"
              value={authorName}
              onChange={(event) => setAuthorName(event.target.value)}
              placeholder="可选，用于 Library 过滤和查询"
            />
          </label>
          <label>组织
            <input
              className="input"
              value={organizationName}
              onChange={(event) => setOrganizationName(event.target.value)}
              placeholder="可选，例如券商、研究团队或知识来源"
            />
          </label>
          <div className="modal-actions">
            <button className="ghost" onClick={props.onCancel}>取消</button>
            <button
              className="primary"
              onClick={() => props.onSave({
                display_title: isSingleFile && titleMode === "manual" ? displayTitle.trim() : "",
                title_mode: titleMode,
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

function isLocalVideoUploadFile(file: File) {
  return /\.(avi|m4v|mkv|mov|mp4|webm)$/i.test(file.name);
}

function isSupportedLocalUploadFile(file: File) {
  return /\.(avi|m4v|mkv|mov|mp4|webm|pdf|md|markdown|txt)$/i.test(file.name);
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

function ConfirmDialog({
  request,
  onClose,
}: {
  request: ConfirmRequest;
  onClose: (confirmed: boolean) => void;
}) {
  return (
    <div className="modal-backdrop" onClick={() => onClose(false)}>
      <div className="modal-card confirm-modal" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>{request.title}</span>
          <button className="mini-danger" onClick={() => onClose(false)}>×</button>
        </div>
        {request.body && <p className="confirm-body">{request.body}</p>}
        <div className="modal-actions padded">
          <button className="ghost" onClick={() => onClose(false)}>Cancel</button>
          <button
            className={request.tone === "danger" ? "danger" : "primary"}
            onClick={() => onClose(true)}
          >
            {request.confirmLabel || "Confirm"}
          </button>
        </div>
      </div>
    </div>
  );
}

function SeriesPage({
  refreshItems,
  items,
  confirmAction,
}: {
  refreshItems: () => void;
  items: ItemSummary[];
  confirmAction: (options: Omit<ConfirmRequest, "resolve">) => Promise<boolean>;
}) {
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
  const creatorCandidates = useMemo(
    () => uniqueSorted(items.map((item) => item.creator)),
    [items]
  );
  const sourceTypeCandidates = useMemo(
    () => uniqueSorted(items.map((item) => item.source_type)),
    [items]
  );
  const organizationCandidates = useMemo(
    () => uniqueSorted(items.flatMap((item) => item.organizations || [])),
    [items]
  );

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
    if (!id) return;
    const confirmed = await confirmAction({
      title: `Delete ${id}?`,
      body: "已写入 note 的旧 tag 不会自动清掉，需要重扫。",
      confirmLabel: "Delete",
      tone: "danger",
    });
    if (!confirmed) return;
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
            <ComboInput
              value={draft.organization_name || ""}
              onChange={(value) => setDraft({ ...draft, organization_name: value })}
              suggestions={organizationCandidates}
              placeholder="可选组织名"
            />
          </label>
          <label>Enabled
            <ComboInput
              value={draft.enabled === false ? "Disabled" : "Enabled"}
              onChange={(value) => setDraft({ ...draft, enabled: value !== "Disabled" })}
              suggestions={["Enabled", "Disabled"]}
              readOnly
            />
          </label>
          <label className="wide">Search description
            <textarea className="modal-textarea" value={draft.query_description || draft.description || ""} onChange={(event) => setDraft({ ...draft, query_description: event.target.value, description: event.target.value })} />
          </label>
          <label className="wide">Classification clues
            <textarea className="modal-textarea" value={draft.classifier_description || ""} onChange={(event) => setDraft({ ...draft, classifier_description: event.target.value })} />
          </label>
          <TokenPicker
            label="Creators"
            values={draft.creators || []}
            candidates={creatorCandidates}
            onChange={(values) => setDraft({ ...draft, creators: values })}
            placeholder="输入或选择 creator"
          />
          <TokenPicker
            label="Source types"
            values={draft.source_types || []}
            candidates={sourceTypeCandidates}
            onChange={(values) => setDraft({ ...draft, source_types: values })}
            placeholder="输入或选择 source type"
          />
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
          creatorCandidates={creatorCandidates}
          sourceTypeCandidates={sourceTypeCandidates}
          organizationCandidates={organizationCandidates}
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
  creatorCandidates: string[];
  sourceTypeCandidates: string[];
  organizationCandidates: string[];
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
            <ComboInput
              value={draft.organization_name || ""}
              onChange={(value) => props.setDraft({ ...draft, organization_name: value })}
              suggestions={props.organizationCandidates}
              placeholder="可选组织名"
            />
          </label>
          <label>Enabled
            <ComboInput
              value={draft.enabled === false ? "Disabled" : "Enabled"}
              onChange={(value) => props.setDraft({ ...draft, enabled: value !== "Disabled" })}
              suggestions={["Enabled", "Disabled"]}
              readOnly
            />
          </label>
          <label className="wide">Search description
            <textarea className="modal-textarea" value={draft.query_description || draft.description || ""} onChange={(event) => props.setDraft({ ...draft, query_description: event.target.value, description: event.target.value })} />
          </label>
          <label className="wide">Classification clues
            <textarea className="modal-textarea" value={draft.classifier_description || ""} onChange={(event) => props.setDraft({ ...draft, classifier_description: event.target.value })} />
          </label>
          <TokenPicker
            label="Creators"
            values={draft.creators || []}
            candidates={props.creatorCandidates}
            onChange={(values) => props.setDraft({ ...draft, creators: values })}
            placeholder="输入或选择 creator"
          />
          <TokenPicker
            label="Source types"
            values={draft.source_types || []}
            candidates={props.sourceTypeCandidates}
            onChange={(values) => props.setDraft({ ...draft, source_types: values })}
            placeholder="输入或选择 source type"
          />
        </div>
        <div className="modal-actions padded">
          <button className="ghost" onClick={props.onClose}>Cancel</button>
          <button className="primary" disabled={!String(draft.series_id || draft.id || "").trim() || !draft.name.trim()} onClick={props.onSave}>Create</button>
        </div>
      </div>
    </div>
  );
}

function ComboInput({
  value,
  onChange,
  suggestions,
  placeholder = "",
  type = "text",
  readOnly = false,
  onSelect,
  onKeyDown,
  onBlur,
}: {
  value: string;
  onChange: (value: string) => void;
  suggestions?: string[];
  placeholder?: string;
  type?: string;
  readOnly?: boolean;
  onSelect?: (value: string) => void;
  onKeyDown?: (event: React.KeyboardEvent<HTMLInputElement>) => void;
  onBlur?: (event: React.FocusEvent<HTMLInputElement>) => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLSpanElement | null>(null);
  const options = uniqueSorted(suggestions || []);
  const hasSuggestions = options.length > 0;

  useEffect(() => {
    if (!open) return;
    function closeOnOutsideClick(event: MouseEvent) {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    }
    window.addEventListener("mousedown", closeOnOutsideClick);
    return () => window.removeEventListener("mousedown", closeOnOutsideClick);
  }, [open]);

  function choose(nextValue: string) {
    onChange(nextValue);
    onSelect?.(nextValue);
    setOpen(false);
  }

  return (
    <span ref={rootRef} className={`combo-input ${open ? "open" : ""}`}>
      <input
        className="input"
        type={type}
        value={value}
        placeholder={placeholder}
        readOnly={readOnly}
        onChange={(event) => onChange(event.target.value)}
        onFocus={() => undefined}
        onKeyDown={(event) => {
          if (event.key === "Escape") setOpen(false);
          onKeyDown?.(event);
        }}
        onBlur={onBlur}
        autoComplete="off"
      />
      {hasSuggestions && (
        <button
          type="button"
          className="combo-trigger"
          aria-label="Open suggestions"
          aria-expanded={open}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => setOpen(!open)}
        >
          ▾
        </button>
      )}
      {open && hasSuggestions && (
        <span className="combo-menu">
          {options.map((option) => (
            <button
              type="button"
              className={value === option ? "active" : ""}
              key={option}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(option)}
            >
              {option}
            </button>
          ))}
        </span>
      )}
    </span>
  );
}

function TokenPicker({
  label,
  values,
  candidates,
  onChange,
  placeholder,
}: {
  label: string;
  values: string[];
  candidates: string[];
  onChange: (values: string[]) => void;
  placeholder: string;
}) {
  const [draft, setDraft] = useState("");
  function addTokens(raw: string) {
    const next = raw
      .split(/[\n,，]/)
      .map((part) => part.trim())
      .filter(Boolean);
    if (!next.length) return;
    onChange(uniqueSorted([...values, ...next]));
    setDraft("");
  }
  return (
    <div className="token-picker-field">
      <span>{label}</span>
      <div className="token-picker">
        <div className="token-list">
          {values.map((value) => (
            <button
              className="token-chip"
              key={value}
              onClick={() => onChange(values.filter((item) => item !== value))}
              title="移除"
            >
              {value}<span>×</span>
            </button>
          ))}
          {!values.length && <span className="token-empty">Any</span>}
        </div>
        <div className="token-entry">
          <ComboInput
            value={draft}
            placeholder={placeholder}
            suggestions={candidates}
            onChange={setDraft}
            onSelect={(value) => addTokens(value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                addTokens(draft);
              }
            }}
            onBlur={() => addTokens(draft)}
          />
          <button className="ghost compact" onClick={() => addTokens(draft)}>Add</button>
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
      if (usesCodexAnswerModel(setting.key, drafts)) return false;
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
    return Array.from(map.entries()).sort(([left], [right]) => {
      const leftIndex = SETTINGS_GROUP_ORDER.indexOf(left);
      const rightIndex = SETTINGS_GROUP_ORDER.indexOf(right);
      if (leftIndex >= 0 || rightIndex >= 0) {
        return (leftIndex >= 0 ? leftIndex : 999) - (rightIndex >= 0 ? rightIndex : 999);
      }
      return left.localeCompare(right);
    });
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
  onSaveZsxq,
}: {
  bilibili: BilibiliAuthStatus | null;
  zsxq: ZsxqAuthStatus | null;
  sourceSettings: AppSetting[];
  drafts: Record<string, string>;
  setDrafts: (drafts: Record<string, string>) => void;
  onRefresh: () => void;
  onBilibiliLogin: () => void;
  onSaveZsxq: () => void;
}) {
  const zsxqRows = sourceSettings.filter((setting) => setting.key === "KB_ZSXQ_ACCESS_TOKEN");
  return (
    <section className="auth-grid">
      <article className="auth-card">
        <header>
          <div>
            <h2>Bilibili</h2>
            <p>{bilibili?.uname || bilibili?.mid || "Bilibili cookie"}</p>
          </div>
          <StatusPill ok={Boolean(bilibili?.logged_in)} text={bilibili?.logged_in ? "已登录" : "需登录"} />
        </header>
        <dl>
          <div><dt>Cookie</dt><dd>{bilibili?.cookie_present ? "已找到" : "缺失"}</dd></div>
          <div><dt>过期时间</dt><dd>{bilibili?.expires_at ? formatDateTime(bilibili.expires_at) : "未知"}</dd></div>
        </dl>
        {bilibili?.error && <p className="auth-error">{bilibili.error}</p>}
        <div className="auth-actions">
          <button className="secondary" onClick={onRefresh}>检测</button>
          <button className="secondary accent-action" onClick={onBilibiliLogin}>扫码登录</button>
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
          <button className="secondary accent-action" onClick={onSaveZsxq}>保存配置</button>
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
      {rows.map((setting) => {
        const codexAnswer = usesCodexAnswerModel(setting.key, drafts);
        return (
          <label className="setting-field" key={setting.key}>
            <span className="setting-label">
              <strong>{setting.label}</strong>
              {codexAnswer && <small>跟随 Normalize 中的 Codex Model</small>}
            </span>
            {setting.is_secret && setting.has_value && (
              <span className="masked-secret" aria-label={`${setting.label} is configured`}>
                {formatMaskedSecret(setting.masked_value)}
              </span>
            )}
            {codexAnswer ? (
              <input className="input" value={drafts.KB_CODEX_MODEL || ""} readOnly />
            ) : (
              <SettingControl
                setting={setting}
                value={drafts[setting.key] || ""}
                suggestions={settingSuggestions(setting.key, drafts.KB_LLM_BASE_URL || "")}
                onChange={(value) => setDrafts({ ...drafts, [setting.key]: value })}
              />
            )}
          </label>
        );
      })}
    </div>
  );
}

function SettingControl({
  setting,
  value,
  suggestions,
  onChange,
}: {
  setting: AppSetting;
  value: string;
  suggestions: string[];
  onChange: (value: string) => void;
}) {
  return (
    <span className="setting-control">
      <ComboInput
        type={setting.is_secret ? "password" : "text"}
        value={value}
        placeholder={setting.is_secret ? (setting.has_value ? "输入新值以更新" : "未配置") : ""}
        suggestions={setting.is_secret ? [] : suggestions}
        onChange={onChange}
      />
    </span>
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

function AddJobsView({ jobs, onCancel }: { jobs: AddJob[]; onCancel: (jobId: string) => void }) {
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
            <div className="job-card-actions">
              {["queued", "pending"].includes(job.status) && (
                <button className="ghost compact" onClick={() => onCancel(job.job_id)}>Cancel</button>
              )}
              <small>{job.job_id.slice(0, 8)}</small>
            </div>
          </header>
          <p className="job-target" title={job.current_target || job.targets[0]}>
            {formatJobTarget(job.current_target || job.targets[0])}
          </p>
          <PipelineTimeline job={job} />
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

type PipelineStageState = "pending" | "running" | "succeeded" | "failed";

function PipelineTimeline({ job }: { job: AddJob }) {
  const stages = buildPipelineStages(job);
  return (
    <div className="pipeline-timeline" aria-label="Pipeline progress">
      {stages.map((stage, index) => (
        <div className={`pipeline-stage ${stage.status}`} key={stage.name}>
          <span className="pipeline-node">{stage.status === "succeeded" ? "✓" : stage.status === "failed" ? "!" : index + 1}</span>
          <span className="pipeline-label">{stage.label}</span>
        </div>
      ))}
    </div>
  );
}

function buildPipelineStages(job: AddJob): Array<{ name: string; label: string; status: PipelineStageState }> {
  const options = job.options || {};
  const expected = job.mode === "resume_item"
    ? [
        ["retry_download", "Download", true],
        ["extract", "Extract", options.extract !== false],
        ["normalize", "Normalize", options.normalize !== false],
        ["classify_series", "Series", options.classify_series !== false],
        ["index", "Index", options.index !== false],
      ]
    : [
        ["add", "Add", true],
        ["extract", "Extract", true],
        ["normalize", "Normalize", options.normalize !== false],
        ["classify_series", "Series", options.classify_series !== false],
        ["index", "Index", options.index !== false],
      ];
  const steps = (job.steps || []) as Array<{ name?: string; status?: string }>;
  return expected
    .filter(([, , enabled]) => Boolean(enabled))
    .map(([name, label]) => ({
      name: String(name),
      label: String(label),
      status: pipelineStageStatus(String(name), steps, job),
    }));
}

function pipelineStageStatus(name: string, steps: Array<{ name?: string; status?: string }>, job: AddJob): PipelineStageState {
  const matching = steps.filter((step) => step.name === name);
  if (matching.some((step) => step.status === "failed")) return "failed";
  if (matching.some((step) => step.status === "running")) return "running";
  if (matching.some((step) => step.status === "succeeded")) return "succeeded";
  if (job.status === "failed" || job.status === "completed_with_errors") {
    const failedIndex = steps.findIndex((step) => step.status === "failed");
    const thisIndex = steps.findIndex((step) => step.name === name);
    if (thisIndex >= 0 && failedIndex >= 0 && thisIndex >= failedIndex) return "failed";
  }
  return "pending";
}

function formatJobTarget(value: string | undefined) {
  const target = String(value || "").trim();
  if (!target) return "waiting";
  const itemMatch = target.match(/^(item_)([a-f0-9]{8,})$/);
  if (itemMatch) return `item · ${itemMatch[2].slice(0, 6)}…${itemMatch[2].slice(-4)}`;
  if (target.length <= 72) return target;
  return `${target.slice(0, 42)}…${target.slice(-18)}`;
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
          <details className="export-citations">
            <summary>Sources <span>{result.citations.length}</span></summary>
            <ol>
              {result.citations.map((citation) => (
                <li key={citation.id}>
                  <strong>{citation.id}</strong>
                  <span>{citation.title}</span>
                  <em>{citation.creator} · {formatDate(citation.published_at)} · Card {citation.card_index ?? "-"}{citation.topic ? ` · ${citation.topic}` : ""}</em>
                </li>
              ))}
            </ol>
          </details>
        )}
        <RetrievalUsagePanel result={result} defaultOpen={false} />
        <ExportDisclaimer />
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
  const [busy, setBusy] = useState<"jpg" | "mobile-jpg" | "pdf" | null>(null);
  async function exportJpeg() {
    setBusy("jpg");
    try {
      await exportElementAsJpeg(targetRef.current, filename);
    } finally {
      setBusy(null);
    }
  }
  async function exportMobileJpeg() {
    setBusy("mobile-jpg");
    try {
      await exportElementAsMobileJpeg(targetRef.current, filename);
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
      <button className="ghost" disabled={!!busy} onClick={exportJpeg}>{busy === "jpg" ? "Exporting..." : "JPG"}</button>
      <button className="ghost" disabled={!!busy} onClick={exportMobileJpeg}>{busy === "mobile-jpg" ? "Exporting..." : "Mobile JPG"}</button>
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
        <RetrievalUsagePanel result={result} defaultOpen />
        <Stage title="Grouped hits" hits={result.retrieval.grouped_hits} />
        <Stage title="Reranked cards" hits={result.retrieval.hits} />
        <Stage title="BM25 hits" hits={result.retrieval.bm25_hits} />
        <Stage title="Vector hits" hits={result.retrieval.vector_hits} />
      </div>
    );
  }
  return <EvidenceByItem citations={result.citations} onOpenCitation={onOpenCitation} />;
}

function RetrievalUsagePanel({ result, defaultOpen = false }: { result: AskResult; defaultOpen?: boolean }) {
  const embeddingUsage = result.retrieval?.retrieval_plan?.embedding_usage;
  const rerankUsage = result.retrieval?.rerank_raw_response?.usage;
  const usages = [embeddingUsage, rerankUsage].filter(Boolean) as TokenUsage[];
  if (!usages.length) return null;
  return (
    <details open={defaultOpen} className="stage token-usage-panel">
      <summary>Token usage <span>{formatNumber(sumUsages(usages).total_tokens)}</span></summary>
      <div className="cost-stage-grid compact">
        {embeddingUsage && (
          <div className="cost-stage">
            <strong>Embedding</strong>
            <span>{String(result.retrieval.retrieval_plan?.embedding_model || "")}</span>
            <small>{formatNumber(embeddingUsage.prompt_tokens)} in · {formatNumber(embeddingUsage.completion_tokens)} out</small>
          </div>
        )}
        {rerankUsage && (
          <div className="cost-stage">
            <strong>Rerank</strong>
            <span>{String(result.retrieval.retrieval_plan?.rerank_request?.model || "")}</span>
            <small>{formatNumber(rerankUsage.prompt_tokens)} in · {formatNumber(rerankUsage.completion_tokens)} out</small>
          </div>
        )}
      </div>
    </details>
  );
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

function Stage({ title, hits }: { title: string; hits: RetrievalStageHit[] }) {
  return (
    <details open={title === "Grouped hits"} className="stage">
      <summary>{title} <span>{hits?.length || 0}</span></summary>
      {hits.slice(0, 12).map((hit, index) => (
        <div className="stage-hit" key={`${title}-${index}`}>
          <strong>{hit.title}</strong>
          <small>score {hit.score == null ? "–" : formatScore(hit.score)}</small>
        </div>
      ))}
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
          <p>{detail.item.creator}{detail.item.creator_inferred ? "（推断）" : ""} · {formatDate(detail.item.published_at)} · {detail.item.source_type_label || detail.item.source_type}</p>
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
        {(detail.normalize_stage_runs?.length || detail.llm_usage_events?.length || detail.visual_enhanced_cost) && (
          <NormalizeDiagnosticsPanel
            stageRuns={detail.normalize_stage_runs || []}
            usageEvents={detail.llm_usage_events || []}
            visualCost={detail.visual_enhanced_cost}
          />
        )}
        <ExportDisclaimer />
      </div>
      {detail.visual_enhanced_report && note.schema_version !== 3 && (
        <VisualEnhancedPanel
          report={detail.visual_enhanced_report}
          cost={detail.visual_enhanced_cost}
        />
      )}
    </div>
  );
}

function ExportDisclaimer() {
  return (
    <section className="export-disclaimer export-only" aria-label="免责声明">
      <div className="export-disclaimer-kicker">Disclaimer</div>
      <p className="export-disclaimer-copy">
        本内容基于公开资料、用户上传资料或会议/视频转写内容自动整理生成，可能包含 AI 摘要、转写误差、识别误差或信息遗漏，仅供学习、研究和信息归档参考。<br />
        本内容可能包含对第三方公开资料、音视频、会议纪要或用户上传材料的摘要与转述，不代表开发者、整理者或原作者的立场，相关原始内容的著作权及其他权利归原权利人所有。本内容不替代原文、原视频或原始报告。引用、转述或展示相关内容时，请优先查阅并遵守原始来源的版权声明、转载规则和授权要求。如权利人认为本内容存在不当使用，请联系删除或调整。<br />
        本内容仅供接收方内部学习、研究和交流使用。未经整理者及相关权利人许可，请勿公开发布、转载、改编、售卖，或以任何可能替代原始内容、影响原始内容正常传播和商业价值的方式进行二次传播。<br />
        本内容不构成任何证券、基金、期货、商品、数字资产或其他投资标的的投资建议、买卖推荐、报价邀请、收益承诺或交易依据，也未考虑任何读者的具体财务状况、投资目标、投资期限和风险承受能力。市场价格可能受宏观经济、政策监管、利率、汇率、信用、流动性、公司经营、地缘政治及其他不可预见因素影响而波动，投资可能发生本金损失。过往表现、历史数据或他人观点不代表未来结果，因使用本内容产生的任何直接或间接后果，整理者不承担责任。
      </p>
    </section>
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
  usageEvents,
  visualCost,
}: {
  stageRuns: NormalizeStageRun[];
  usageEvents: Array<{ operation: string; model?: string; usage_json?: TokenUsage; created_at?: string }>;
  visualCost: VisualEnhancedCost | null;
}) {
  return (
    <details className="visual-source-notes visual-diagnostics-panel">
      <summary>Token usage</summary>
      <TokenUsageFlow
        stageRuns={stageRuns}
        usageEvents={usageEvents}
        visualCost={visualCost}
      />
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

type UsageFlowNode = {
  id: string;
  title: string;
  subtitle?: string;
  usage?: TokenUsage;
  status?: string;
};

function TokenUsageFlow({
  stageRuns,
  usageEvents,
  visualCost,
}: {
  stageRuns: NormalizeStageRun[];
  usageEvents: Array<{ operation: string; model?: string; usage_json?: TokenUsage; created_at?: string }>;
  visualCost: VisualEnhancedCost | null;
}) {
  const diagram = buildUsageDiagram(stageRuns, usageEvents, visualCost);
  if (!diagram.nodes.length) return <p className="muted">No token usage recorded.</p>;
  return (
    <div className="usage-diagram" aria-label="Token usage flow">
      <svg className="usage-diagram-lines" viewBox="0 0 820 244" aria-hidden="true">
        {(diagram.stage2 || diagram.embedding) && <path d="M140 122 H198" />}
        {diagram.embedding && <path d="M174 122 V208 H198" />}
        {diagram.stage2 && (diagram.text || diagram.vision) && (
          <path
            d={
              diagram.vision && diagram.text
                ? "M358 122 H387 M387 36 V208 M387 36 H416 M387 208 H416"
                : diagram.vision
                  ? "M358 122 H387 V36 H416"
                  : "M358 122 H387 V208 H416"
            }
          />
        )}
        {diagram.vision && diagram.frameSelection && <path d="M596 36 H654" />}
      </svg>
      <UsageDiagramBox node={diagram.total} slot="total" />
      {diagram.stage2 && <UsageDiagramBox node={diagram.stage2} slot="stage2" />}
      {diagram.embedding && <UsageDiagramBox node={diagram.embedding} slot="embedding" />}
      {diagram.vision && <UsageDiagramBox node={diagram.vision} slot="vision" />}
      {diagram.frameSelection && <UsageDiagramBox node={diagram.frameSelection} slot="frame" />}
      {diagram.text && <UsageDiagramBox node={diagram.text} slot="text" />}
      {!!diagram.extras.length && (
        <div className="usage-diagram-extras">
          {diagram.extras.map((node) => <UsageDiagramBox key={node.id} node={node} />)}
        </div>
      )}
    </div>
  );
}

function UsageDiagramBox({ node, slot }: { node: UsageFlowNode; slot?: string }) {
  return (
    <div className={`usage-diagram-box ${node.status || ""} ${slot ? `slot-${slot}` : ""}`}>
      <strong>{node.title}</strong>
      {node.subtitle && <span>{node.subtitle}</span>}
      <small>{formatUsageInOut(node.usage)}</small>
    </div>
  );
}

function buildUsageDiagram(
  stageRuns: NormalizeStageRun[],
  usageEvents: Array<{ operation: string; model?: string; usage_json?: TokenUsage; created_at?: string }>,
  visualCost: VisualEnhancedCost | null,
): {
  nodes: UsageFlowNode[];
  total: UsageFlowNode;
  embedding: UsageFlowNode | null;
  stage2: UsageFlowNode | null;
  text: UsageFlowNode | null;
  vision: UsageFlowNode | null;
  frameSelection: UsageFlowNode | null;
  extras: UsageFlowNode[];
} {
  const embeddingEvents = usageEvents.filter((event) => event.operation.startsWith("embedding"));
  const stage1Runs = stageRuns.filter((run) => run.stage === "stage1_text");
  const stage2Runs = stageRuns.filter((run) => run.stage === "stage2_merge" || run.stage === "visual_enhanced_merge");
  const visualRunStages = stageRuns.filter((run) => isVisualUsageStage(run.stage));
  const otherRuns = stageRuns.filter((run) => {
    if (["stage1_text", "stage2_merge", "visual_enhanced_merge"].includes(run.stage)) return false;
    return !isVisualUsageStage(run.stage);
  });
  const visualCostStages = buildVisualCostStages(visualCost || {});
  const visualStages = visualCostStages.length ? visualCostStages : visualRunStages.map((run) => ({
    stage: run.stage,
    model: run.model,
    usage: run.usage_json,
    status: run.status,
  }));
  const frameSelectionStages = visualStages.filter((stage) => stage.stage.includes("selection") || stage.stage.includes("select"));
  const visionStages = visualStages.filter((stage) => !frameSelectionStages.includes(stage));
  const embedding = embeddingEvents.length ? {
    id: "embedding",
    title: "Embedding",
    subtitle: summarizeModels(embeddingEvents.map((event) => event.model)),
    usage: sumUsages(embeddingEvents.map((event) => event.usage_json || {})),
  } : null;
  const text = stage1Runs.length ? buildStageGroupNode("stage1_text", "Text extraction", stage1Runs) : null;
  const stage2 = stage2Runs.length ? buildStageGroupNode("stage2_merge", "Stage2 merge", stage2Runs) : null;
  const vision = visionStages.length ? {
    id: "vision",
    title: "Vision extraction",
    subtitle: summarizeModels(visionStages.map((stage) => stage.model)) || "no selected frames",
    usage: sumUsages(visionStages.map((stage) => stage.usage || {})),
  } : null;
  const frameSelection = frameSelectionStages.length ? {
    id: "frame-selection",
    title: "Frame selection",
    subtitle: summarizeModels(frameSelectionStages.map((stage) => stage.model)),
    usage: sumUsages(frameSelectionStages.map((stage) => stage.usage || {})),
  } : null;
  const extras = otherRuns.map((run, index) => ({
    id: `stage-other-${index}`,
    title: formatStageName(run.stage, run.metadata_json),
    subtitle: `${run.model || "-"} · ${run.status}`,
    usage: run.usage_json,
    status: run.status,
  }));
  const total = {
    id: "total",
    title: "Total",
    subtitle: "recorded usage",
    usage: sumUsages([
      ...stageRuns
        .filter((run) => !(visualCostStages.length && isVisualUsageStage(run.stage)))
        .map((run) => run.usage_json || {}),
      ...usageEvents.map((event) => event.usage_json || {}),
      ...(visualCostStages.length ? visualCostStages.map((stage) => stage.usage || {}) : []),
    ]),
  };
  const nodes = [embedding, stage2, text, vision, frameSelection, ...extras].filter(Boolean) as UsageFlowNode[];
  return { nodes, total, embedding, stage2, text, vision, frameSelection, extras };
}

function isVisualUsageStage(stage: string) {
  return stage.includes("visual") || stage.includes("vision") || stage.includes("frame_selection") || stage.includes("frame-select");
}

function buildStageGroupNode(stage: string, title: string, runs: NormalizeStageRun[]): UsageFlowNode {
  return {
    id: stage,
    title,
    subtitle: runs.length > 1
      ? `${summarizeModels(runs.map((run) => run.model))} · ${runs.length} chunks`
      : summarizeModels(runs.map((run) => run.model)),
    usage: sumUsages(runs.map((run) => run.usage_json || {})),
    status: summarizeStatus(runs),
  };
}

function formatUsageInOut(usage?: TokenUsage) {
  const prompt = usage?.prompt_tokens || 0;
  const completion = usage?.completion_tokens || 0;
  const total = usage?.total_tokens || 0;
  if (!prompt && !completion && total) return `${formatNumber(total)} total`;
  if (total && total !== prompt + completion) {
    return `${formatNumber(prompt)} in · ${formatNumber(completion)} out · ${formatNumber(total)} total`;
  }
  return `${formatNumber(usage?.prompt_tokens)} in · ${formatNumber(usage?.completion_tokens)} out`;
}

function summarizeModels(models: Array<string | undefined>) {
  const values = Array.from(new Set(models.filter(Boolean).map(String)));
  if (!values.length) return "";
  if (values.length === 1) return values[0];
  return `${values[0]} +${values.length - 1}`;
}

function summarizeStatus(runs: NormalizeStageRun[]) {
  if (runs.some((run) => run.status === "failed")) return "failed";
  if (runs.some((run) => run.status === "submitted" || run.status === "running")) return "running";
  if (runs.every((run) => run.status === "succeeded")) return "succeeded";
  return "";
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

function formatStageName(value: string, metadata?: Record<string, unknown>) {
  const label = value
    .replace("stage1_text", "Text extraction")
    .replace("stage2_merge", "Second-pass merge")
    .replace("visual_frame_selection", "Frame selection")
    .replace("visual_select", "Frame selection")
    .replace("visual_recognition", "Vision extraction")
    .replace("visual_recognize", "Vision extraction")
    .replace("visual_frame_recognition", "Vision extraction")
    .replace("visual_enhanced_merge", "Second-pass merge");
  if (value === "stage1_text") {
    const chunkIndex = Number(metadata?.chunk_index);
    const chunkCount = Number(metadata?.chunk_count);
    if (Number.isFinite(chunkIndex) && Number.isFinite(chunkCount) && chunkCount > 1) {
      return `${label} ${chunkIndex}/${chunkCount}`;
    }
  }
  return label;
}

function formatOperationName(value: string) {
  return value
    .replace("embedding_index", "Embedding index")
    .replace("embedding_query", "Embedding query")
    .replace(/_/g, " ");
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

function uniqueSorted(values: string[]) {
  return Array.from(new Set(values.map((value) => value.trim()).filter(Boolean)))
    .sort((a, b) => a.localeCompare(b, "zh-CN"));
}

function isTencentMeetingCurl(value: string) {
  const text = value.trim();
  return /^curl\s+/i.test(text) && (text.includes("meeting.tencent.com") || text.includes(".cos.meeting.tencent.com/") || text.includes("TM-"));
}

function fileStem(name: string) {
  return name.replace(/\.[^.]+$/, "");
}

function hasTencentMeetingMetadata(metadata: AddTargetMetadata | undefined) {
  return Boolean(metadata && (metadata.display_title || metadata.author_name || metadata.organization_name));
}

function extractTencentMeetingFilename(value: string) {
  const match = value.match(/TM-\d{14}-\d+-recording-\d+(?:_[A-Za-z0-9_-]+)?\.mp4/i);
  return match ? match[0] : "";
}

function loadTheme(): "light" | "dark" {
  const stored = window.localStorage.getItem("pkb.theme");
  if (stored === "light" || stored === "dark") return stored;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

createRoot(document.getElementById("root")!).render(<App />);
