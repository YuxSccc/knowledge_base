import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import type { ItemSummary, SeriesDefinition } from "./types";
import { type ConfirmRequest, ComboInput, TokenPicker, uniqueSorted } from "./controls";

export function SeriesPage({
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
