export type Page = "ask" | "library" | "search" | "add" | "series" | "settings";
export type NormalizeMode = "research" | "insights";

export type ItemSummary = {
  item_id: string;
  title: string;
  creator: string;
  creator_inferred?: boolean;
  source_type: string;
  source_type_label: string;
  source_url: string;
  published_at: string;
  status: string;
  series: Array<{ id?: string; name?: string; organization_name?: string }>;
  organizations: string[];
  normalized_status: string;
  normalized_error: string;
  index_status: string;
  index_error: string;
  health_status: "ok" | "warn" | "error";
  health_label: string;
  health_reason: string;
  can_resume: boolean;
  resume_from?: string | null;
  schema_version?: number;
  topic_card_count: number;
  source_shape: string;
  coverage_density: string;
  doc_summary: string;
  primary_topics: string[];
};

export type LibraryQuery = {
  page: number;
  page_size: number;
  q?: string;
  source?: string;
  creator?: string;
  health?: "all" | ItemSummary["health_status"];
};

export type LibraryResult = {
  items: ItemSummary[];
  source_types: string[];
  source_labels: Record<string, string>;
  creators: string[];
  organizations: string[];
  counts: Record<NonNullable<LibraryQuery["health"]>, number>;
  page: number;
  page_size: number;
  total: number;
  total_items: number;
  total_cards: number;
};

export type TopicCard = {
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

export type NormalizedNote = {
  status: string;
  note_json: {
    normalize_mode?: NormalizeMode;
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

export type TokenUsage = {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
};

export type NormalizeStageRun = {
  stage: string;
  status: string;
  model: string;
  usage_json?: TokenUsage;
  metadata_json?: Record<string, unknown>;
  updated_at?: string;
  error_text?: string | null;
};

export type LlmUsageEvent = {
  event_id: string;
  scope_type: string;
  scope_id: string;
  operation: string;
  provider: string;
  model?: string;
  usage_json?: TokenUsage;
  metadata_json?: Record<string, unknown>;
  created_at: string;
};

export type VisualEnhancedCost = {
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

export type ItemDetail = {
  item: ItemSummary;
  raw_item: Record<string, unknown>;
  assets: Array<Record<string, unknown>>;
  normalized: NormalizedNote | null;
  normalize_stage_runs: NormalizeStageRun[];
  llm_usage_events?: LlmUsageEvent[];
  model_note: string | null;
  visual_enhanced_report: string | null;
  visual_source_notes: string | null;
  visual_enhanced_cost: VisualEnhancedCost | null;
  extracted_files: Array<{ name: string; rel_path: string; size_bytes: number }>;
  raw_files: Array<{ name: string; rel_path: string; size_bytes: number }>;
};

export type Citation = {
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

export type RetrievalStageHit = {
  title: string;
  score: number | null;
};

export type AskResult = {
  query: string;
  schema: Record<string, unknown>;
  answerability: { status: string; reasons: string[] };
  answer_markdown: string;
  citations: Citation[];
  retrieval: {
    grouped_hits: RetrievalStageHit[];
    hits: RetrievalStageHit[];
    bm25_hits: RetrievalStageHit[];
    vector_hits: RetrievalStageHit[];
    retrieval_plan: {
      embedding_model?: string;
      embedding_usage?: TokenUsage;
      rerank_request?: { model?: string };
    };
    rerank_raw_response?: { usage?: TokenUsage };
  };
};

export type HistoryEntry = {
  history_id: string;
  query: string;
  limit_items?: number;
  created_at: string;
  answer_markdown: string;
  result: AskResult;
};

type BilibiliVideo = { id: string; title: string; url: string; published_at: string | null };
export type BilibiliSubscription = {
  preset_id: string;
  enabled: boolean;
  checking: boolean;
  initialized: boolean;
  last_checked_at: string | null;
  error: string;
  pending: BilibiliVideo[];
};

export type AddPreset = {
  preset_id: string;
  label: string;
  target: string;
  created_at: string;
  updated_at: string;
};

type ProgressStatus = "completed" | "failed" | "remaining" | "skipped";

type JobProgress = {
  counts: Record<ProgressStatus, number>;
  active: { stage: string; label: string | null } | null;
  items: Array<{
    key: string;
    label: string;
    stage: string;
    status: ProgressStatus;
    error?: string | null;
    resume_id?: string | null;
  }>;
};

export type AddJob = {
  progress?: JobProgress;
  job_id: string;
  normalize_mode?: NormalizeMode | null;
  mode?: string;
  status: string;
  targets: string[];
  options?: Record<string, boolean>;
  current_target_index: number;
  current_target: string;
  steps: Array<Record<string, any>>;
  results: Array<Record<string, any>>;
  errors: Array<Record<string, any>>;
  logs: string[];
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
  cancel_requested?: boolean;
};

export type AddTargetMetadata = {
  display_title?: string;
  title_mode?: string;
  organization_name?: string;
  author_name?: string;
};

export type SeriesDefinition = {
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

export type AppSetting = {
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

export type BilibiliAuthStatus = {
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

export type ZsxqAuthStatus = {
  configured: boolean;
  valid: boolean;
  online_checked: boolean;
  groups_count?: number;
  visible_group?: boolean | null;
  source?: string;
  error?: string;
};

export type BilibiliQrLogin = {
  login_id: string;
  qrcode_url: string;
  qrcode_data_url: string;
  expires_at: string;
};

export type BilibiliQrPoll = {
  status: "waiting_scan" | "waiting_confirm" | "expired" | "succeeded" | "unknown";
  code: number;
  message?: string;
  logged_in?: boolean;
};
