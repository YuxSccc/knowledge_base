import { useMemo, useRef } from "react";
import type { AskResult, Citation, HistoryEntry, ItemDetail, RetrievalStageHit, TokenUsage } from "./types";
import { JsonBlock, EmptyState } from "./controls";
import { ItemDetailView } from "./NoteView";
import { MarkdownContent } from "./Markdown";
import { ExportActions, ExportDisclaimer } from "./ExportActions";
import { safeSourceLink, formatDate, formatDateTime, formatNumber, sumUsages } from "./formatting";

export function AskPage(props: {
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

function formatScore(value: unknown) {
  const number = Number(value || 0);
  return Number.isFinite(number) ? number.toFixed(3) : "-";
}
