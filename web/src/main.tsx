import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import type { AskResult, Citation, HistoryEntry, ItemDetail, ItemSummary, Page } from "./types";
import { SettingsPage } from "./SettingsPage";
import { AskPage } from "./AskPage";
import { LibraryPage } from "./LibraryPage";
import { AddPage } from "./AddPage";
import { SeriesPage } from "./SeriesPage";
import { type ConfirmRequest, ConfirmDialog } from "./controls";
import "./styles.css";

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

function pageFromHash(): Page {
  const value = window.location.hash.replace(/^#/, "");
  return value === "library" || value === "add" || value === "ask" || value === "series" || value === "settings" ? value : "ask";
}

function navigatePage(page: Page) {
  if (window.location.hash !== `#${page}`) {
    window.location.hash = page;
  }
}

function loadTheme(): "light" | "dark" {
  const stored = window.localStorage.getItem("pkb.theme");
  if (stored === "light" || stored === "dark") return stored;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

createRoot(document.getElementById("root")!).render(<App />);
