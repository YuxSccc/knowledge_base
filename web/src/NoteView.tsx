import { useEffect, useRef } from "react";
import type { ItemDetail, NormalizeStageRun, TokenUsage, TopicCard, VisualEnhancedCost } from "./types";
import { Badge, EmptyState } from "./controls";
import { MarkdownContent, InlineMarkdown } from "./Markdown";
import { ExportActions, ExportDisclaimer } from "./ExportActions";
import { formatDate, formatNumber, sumUsages } from "./formatting";

export function ItemDetailView({ detail, selectedCardIndex }: { detail: ItemDetail; selectedCardIndex: number | null }) {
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
  const insights = note.normalize_mode === "insights";
  const source = detail.item.source_url;
  return (
    <div className={insights ? "note-view insight-note" : "note-view"}>
      <ExportActions
        label="Export note"
        filename={note.canonical_title || detail.item.title || detail.item.item_id}
        targetRef={exportRef}
      />
      <div className="note-export-surface export-surface" ref={exportRef}>
        <div className="note-header export-header">
          <span>{insights ? "观点与经验" : "Normalized note"}</span>
          <h2>{note.canonical_title || detail.item.title}</h2>
          <p>{detail.item.creator}{detail.item.creator_inferred ? "（推断）" : ""} · {formatDate(detail.item.published_at)} · {detail.item.source_type_label || detail.item.source_type}</p>
          <div className="badges">
            {!insights && <Badge>{note.source_shape || "unknown shape"}</Badge>}
            {!insights && <Badge>{note.coverage_density || "unknown density"}</Badge>}
            {(note.organizations || []).map((org) => <Badge key={org}>{org}</Badge>)}
            {(note.series || []).map((series) => <Badge key={series.id || series.name}>{series.name || series.id}</Badge>)}
          </div>
        </div>
        {!insights && <section className="note-section">
          <h3>Description</h3>
          <p><InlineMarkdown>{note.doc_description || "No description."}</InlineMarkdown></p>
        </section>}
        <section className="note-section">
          {!insights && <h3>Summary</h3>}
          <p><InlineMarkdown>{insights ? linkTimestamps(note.doc_summary || "", source) : note.doc_summary || "No summary."}</InlineMarkdown></p>
        </section>
        {!!(note.topic_cards || []).length && (
          <nav className="card-nav no-export" aria-label="Topic cards">
            <span>{insights ? "目录" : "Cards"}</span>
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
            if (insights) {
              return (
                <article key={cardIndex} className={`insight-section ${selectedCardIndex === cardIndex ? "selected" : ""}`}
                  ref={(element) => { cardRefs.current[cardIndex] = element; }}>
                  <h3>{card.topic}</h3>
                  {[card.summary, ...card.details].map((paragraph, i) => (
                    <p key={i}><InlineMarkdown>{linkTimestamps(paragraph, source)}</InlineMarkdown></p>
                  ))}
                </article>
              );
            }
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

function linkTimestamps(text: string, source: string) {
  if (!/^https?:\/\/(?:www\.)?bilibili\.com\/video\//i.test(source)) return text;
  const url = new URL(source);
  return text.replace(/\[(\d{2,}):([0-5]\d):([0-5]\d)\](?!\()/g, (stamp, hours, minutes, seconds) => {
    url.searchParams.set("t", String(Number(hours) * 3600 + Number(minutes) * 60 + Number(seconds)));
    return stamp + "(<" + url.href + ">) ";
  });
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
  const finalLabel = stage2Runs.every(run => run.metadata_json?.text_passes === 1) ? "Single pass" : "Stage2 merge";
  const stage2 = stage2Runs.length ? buildStageGroupNode("stage2_merge", finalLabel, stage2Runs) : null;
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

function formatStageName(value: string, metadata?: Record<string, unknown>) {
  if (value === "stage2_merge" && metadata?.text_passes === 1) return "Single pass";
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
