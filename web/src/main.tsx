import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import type { AskResult, Citation, HistoryEntry, ItemDetail, Page } from "./types";
import { SettingsPage } from "./SettingsPage";
import { AskPage } from "./AskPage";
import { SearchPage } from "./SearchPage";
import { LibraryPage } from "./LibraryPage";
import { AddPage } from "./AddPage";
import { SeriesPage } from "./SeriesPage";
import { type ConfirmRequest, ConfirmDialog } from "./controls";
import "./styles.css";

function App() {
  const [hash, setHash] = useState(() => window.location.hash);
  const page = pageFromHash(hash);
  const [theme, setTheme] = useState<"light" | "dark">(() => loadTheme());
  const [askItemId, setAskItemId] = useState<string | null>(null);
  const [askCardIndex, setAskCardIndex] = useState<number | null>(null);
  const [askItem, setAskItem] = useState<ItemDetail | null>(null);
  const [query, setQuery] = useState("最近有什么新的观点和计划");
  const [limit, setLimit] = useState(5);
  const [askResult, setAskResult] = useState<AskResult | null>(null);
  const [askError, setAskError] = useState("");
  const [loadingAsk, setLoadingAsk] = useState(false);
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const [confirmRequest, setConfirmRequest] = useState<ConfirmRequest | null>(null);

  useEffect(() => {
    if (page === "ask") refreshHistory();
  }, [page]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("pkb.theme", theme);
  }, [theme]);

  useEffect(() => {
    const onHashChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHashChange);
    if (!window.location.hash) {
      window.history.replaceState(null, "", "#ask");
    }
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    setAskItem(null);
    if (!askItemId) return;
    const controller = new AbortController();
    api.item(askItemId, controller.signal).then(setAskItem).catch(error => {
      if (!controller.signal.aborted) setAskError(String(error));
    });
    return () => controller.abort();
  }, [askItemId]);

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
      setAskItemId(null);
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
    setAskItemId(null);
    setAskError("");
    setAskResult(entry.result);
    navigatePage("ask");
  }

  async function deleteHistoryEntry(historyId: string) {
    await api.deleteHistory(historyId);
    await refreshHistory();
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
            <button className={page === "search" ? "active" : ""} onClick={() => navigatePage("search")}>Search</button>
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
          history={history}
          runAsk={runAsk}
          onOpenCitation={openCitation}
          onLoadHistory={loadHistoryEntry}
          onDeleteHistory={deleteHistoryEntry}
          selectedItem={askItem}
          selectedCardIndex={askCardIndex}
        />
      )}

      {page === "library" && <LibraryPage confirmAction={confirmAction} hash={hash} />}
      {page === "search" && <SearchPage hash={hash} />}
      {page === "add" && <AddPage confirmAction={confirmAction} />}
      {page === "series" && <SeriesPage confirmAction={confirmAction} />}
      {page === "settings" && <SettingsPage />}
      {confirmRequest && <ConfirmDialog request={confirmRequest} onClose={closeConfirm} />}
    </main>
  );
}

function pageFromHash(hash: string): Page {
  const value = hash.replace(/^#/, "").split("?", 1)[0];
  return value === "library" || value === "search" || value === "add" || value === "ask" || value === "series" || value === "settings" ? value : "ask";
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
