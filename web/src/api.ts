import type {
  AddJob,
  AddPreset,
  AddTargetMetadata,
  AppSetting,
  AskResult,
  BilibiliAuthStatus,
  BilibiliSubscription,
  BilibiliQrLogin,
  BilibiliQrPoll,
  HistoryEntry,
  ItemDetail,
  LibraryQuery,
  LibraryResult,
  NormalizeMode,
  SeriesDefinition,
  ZsxqAuthStatus,
} from "./types";

export const api = {
  items(query: LibraryQuery, signal?: AbortSignal): Promise<LibraryResult> {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    return request(`/api/items?${params}`, { signal });
  },
  item(itemId: string, signal?: AbortSignal): Promise<ItemDetail> {
    return request(`/api/items/${encodeURIComponent(itemId)}`, { signal });
  },
  ask(query: string, limit: number): Promise<AskResult> {
    return request("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, limit })
    });
  },
  createAddJob(targets: string[], metadataByTarget: Record<string, AddTargetMetadata>, mode: NormalizeMode): Promise<AddJob> {
    return request("/api/add-jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ targets, metadata_by_target: metadataByTarget, normalize_mode: mode,
        normalize: true, classify_series: true, index: true })
    });
  },
  createAddFileJob(files: File[], metadata: AddTargetMetadata, mode: NormalizeMode): Promise<AddJob> {
    const body = new FormData();
    for (const file of files) {
      body.append("files", file);
    }
    body.append("metadata_json", JSON.stringify(metadata));
    body.append("normalize_mode", mode);
    return request("/api/add-files", { method: "POST", body });
  },
  addJobs(): Promise<{ jobs: AddJob[]; normalize_modes?: NormalizeMode[] }> {
    return request("/api/add-jobs");
  },
  cancelAddJob(jobId: string): Promise<AddJob> {
    return request(`/api/add-jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  },
  subscriptions(): Promise<{ subscriptions: BilibiliSubscription[] }> {
    return request("/api/subscriptions");
  },
  setSubscription(presetId: string, enabled: boolean): Promise<BilibiliSubscription> {
    return request(`/api/subscriptions/${encodeURIComponent(presetId)}`, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled })
    });
  },
  checkSubscription(presetId: string): Promise<BilibiliSubscription> {
    return request(`/api/subscriptions/${encodeURIComponent(presetId)}/check`, { method: "POST" });
  },
  dismissSubscriptionVideos(presetId: string, ids: string[]): Promise<BilibiliSubscription> {
    return request(`/api/subscriptions/${encodeURIComponent(presetId)}/dismiss`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids })
    });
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
  resumeItem(itemId: string, startAt = "extract", options?: AddJob["options"]): Promise<AddJob> {
    const stages = ["extract", "normalize", "classify_series", "index"];
    const start = Math.max(0, stages.indexOf(startAt));
    const enabled = stages.map((name, i) => [name, i >= start && options?.[name] !== false]);
    return request(`/api/items/${encodeURIComponent(itemId)}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.fromEntries(enabled))
    });
  },
  series(): Promise<{ series: SeriesDefinition[] }> {
    return request("/api/series");
  },
  createSeries(series: SeriesDefinition): Promise<Record<string, unknown>> {
    return request("/api/series", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(series)
    });
  },
  updateSeries(seriesId: string, series: SeriesDefinition): Promise<Record<string, unknown>> {
    return request(`/api/series/${encodeURIComponent(seriesId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...series, series_id: seriesId })
    });
  },
  deleteSeries(seriesId: string): Promise<{ deleted: number }> {
    return request(`/api/series/${encodeURIComponent(seriesId)}`, { method: "DELETE" });
  },
  classifyAllSeries(): Promise<{ results: Array<Record<string, unknown>> }> {
    return request("/api/series/classify", { method: "POST" });
  },
  settings(): Promise<{ settings: AppSetting[]; query_parser_model_override?: string }> {
    return request("/api/settings");
  },
  saveSettings(changes: Record<string, string | null>): Promise<{ updated: number; deleted: number }> {
    return request("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ changes }),
    });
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

export async function request<T>(input: string, init?: RequestInit): Promise<T> {
  const response = await fetch(input, init);
  const contentType = response.headers.get("content-type") || "";
  if (!response.ok) {
    const text = await response.text();
    if (contentType.includes("application/json")) {
      const detail = JSON.parse(text).detail;
      if (typeof detail === "string") throw new Error(detail);
    }
    throw new Error(`${response.status} ${response.statusText}: ${text}`);
  }
  if (!contentType.includes("application/json")) {
    const text = await response.text();
    throw new Error(`Expected JSON from ${input}, got ${contentType || "unknown content type"}: ${text.slice(0, 120)}`);
  }
  return response.json() as Promise<T>;
}
