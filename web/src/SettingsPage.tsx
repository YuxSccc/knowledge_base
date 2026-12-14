import { useEffect, useState, type ReactNode } from "react";
import { api } from "./api";
import type { AppSetting, BilibiliAuthStatus, BilibiliQrLogin, ZsxqAuthStatus } from "./types";
import { ComboInput } from "./controls";
import { formatDateTime } from "./formatting";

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

type Changes = Record<string, string | null>;

const common = [
  "KB_LLM_MODEL", "KB_CODEX_MODEL", "KB_CODEX_REASONING_EFFORT", "KB_ANSWER_BACKEND",
  "KB_NORMALIZE_BACKEND", "KB_VISUAL_FRAME_SELECTION_MODEL", "KB_VISUAL_VISION_MODEL",
];
const connections = ["KB_LLM_BASE_URL", "KB_LLM_API_KEY", "KB_ZSXQ_ACCESS_TOKEN"];
const inherited: Record<string, string> = {
  KB_ANSWER_MODEL: "KB_LLM_MODEL",
  KB_EMBEDDING_BASE_URL: "KB_LLM_BASE_URL",
  KB_EMBEDDING_API_KEY: "KB_LLM_API_KEY",
  KB_RERANK_API_KEY: "KB_LLM_API_KEY",
};
const labels: Record<string, string> = {
  KB_LLM_MODEL: "API text model", KB_LLM_BASE_URL: "API base URL", KB_LLM_API_KEY: "API key",
  KB_LLM_TEMPERATURE: "API temperature", KB_LLM_TIMEOUT_SECONDS: "API timeout (s)",
  KB_ANSWER_MODEL: "API answer model", KB_ANSWER_TEMPERATURE: "API answer temperature",
  KB_CODEX_REASONING_EFFORT: "Reasoning effort",
};

export function SettingsPage() {
  const [settings, setSettings] = useState<AppSetting[]>([]);
  const [changes, setChanges] = useState<Changes>({});
  const [connectionsOpen, setConnectionsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [parserOverride, setParserOverride] = useState("");
  const byKey = Object.fromEntries(settings.map(setting => [setting.key, setting]));
  const count = Object.keys(changes).length;
  const advanced = settings.filter(s => !common.includes(s.key) && !connections.includes(s.key));
  const groups = Array.from(new Set(advanced.map(s => s.group)));

  useEffect(() => { load().catch(err => setError(String(err))); }, []);

  async function load() {
    const response = await api.settings();
    setSettings(response.settings);
    setParserOverride(response.query_parser_model_override || "");
    setChanges({});
    setError("");
  }

  function value(key: string): string {
    if (changes[key] === null) return "Reset on save";
    if (changes[key] !== undefined) return changes[key];
    if (byKey[key]?.source === "default" && inherited[key]) return value(inherited[key]);
    return byKey[key]?.value || "";
  }

  function edit(key: string, next: string | null | undefined) {
    const updated = { ...changes };
    const row = byKey[key];
    const original = row.source === "default" && inherited[key] ? value(inherited[key]) : row.value;
    if (next === undefined || (next !== null && (row.is_secret ? !next.trim() : next === original))) {
      delete updated[key];
    } else {
      updated[key] = next;
    }
    setChanges(updated);
    setMessage("");
    setError("");
  }

  async function save() {
    setSaving(true);
    setError("");
    setMessage("");
    try {
      await api.saveSettings(changes);
      setMessage("Saved " + count + (count === 1 ? " change." : " changes."));
      await load();
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  }

  const url = value("KB_LLM_BASE_URL");
  const provider = url.includes("dashscope.aliyuncs.com") ? "百炼 API" : "API";
  const apiModel = value("KB_LLM_MODEL");
  const codex = value("KB_CODEX_MODEL") + " · " + value("KB_CODEX_REASONING_EFFORT");

  function field(key: string, compact = false) {
    const row = byKey[key];
    if (!row) return null;
    const label = labels[key] || row.label;
    const reset = changes[key] === null;
    const source = key in changes ? (reset ? "Reset on save" : "Edited")
      : row.source === "database" ? "Saved" : row.source === "environment" ? "Environment"
      : inherited[key] ? "Shared" : "Default";
    const backend = key.endsWith("_BACKEND");
    const suggestions = settingSuggestions(key, url);
    return (
      <div className="setting-field" key={key} data-setting={key}>
        <div className="setting-label">
          {!compact && <strong>{label}</strong>}
          <small>{source}</small>
          {(row.source === "database" || key in changes) && (
            <button type="button" className="setting-reset" onClick={() => edit(key, key in changes ? undefined : null)}>
              {key in changes ? "Undo" : "Reset"}
            </button>
          )}
        </div>
        {reset ? <span className="reset-hint">使用环境变量或默认值</span> :
          backend || key === "KB_CODEX_REASONING_EFFORT" ? (
            <select className="input" aria-label={label} value={value(key)} onChange={e => edit(key, e.target.value)}>
              {Array.from(new Set([...suggestions, value(key)])).map(option => (
                <option key={option} value={option}>{backend ? (option === "codex_subagent" ? "Codex" : provider) : option}</option>
              ))}
            </select>
          ) : (
            <ComboInput
              ariaLabel={label}
              type={row.is_secret ? "password" : "text"}
              value={row.is_secret ? changes[key] || "" : value(key)}
              suggestions={suggestions}
              placeholder={row.is_secret ? (row.has_value ? "已配置 · 输入新值以替换" : "未配置") : ""}
              onChange={next => edit(key, next)}
            />
          )}
      </div>
    );
  }

  function route(task: "answer" | "normalize", label: string, hint: string) {
    const key = task === "answer" ? "KB_ANSWER_BACKEND" : "KB_NORMALIZE_BACKEND";
    const model = value(key) === "codex_subagent" ? codex : task === "answer" ? value("KB_ANSWER_MODEL") : apiModel;
    return (
      <div className="model-route" data-task={task}>
        <div><strong>{label}</strong><small>{hint}</small></div>
        {field(key, true)}
        <output>{changes[key] === null ? "Reset on save" : model}</output>
      </div>
    );
  }

  return (
    <section className="settings-workspace">
      <section className="panel settings-panel">
        <header className="settings-header">
          <div className="panel-title">
            <span>Settings</span>
            <div className="panel-actions">
              {count > 0 && <button className="ghost" disabled={saving} onClick={() => { setChanges({}); setError(""); }}>Discard</button>}
              <button className="primary compact" disabled={!count || saving} onClick={save}>
                {saving ? "Saving…" : count ? "Save changes (" + count + ")" : "Save changes"}
              </button>
            </div>
          </div>
          {message && <div role="status" className="notice">{message}</div>}
          {error && <div role="alert" className="error">{error}</div>}
        </header>
        {!settings.length && !error && <div className="empty-state">Loading settings…</div>}
        {!!settings.length && <fieldset className="settings-body" disabled={saving}>
          <legend className="settings-heading">Models</legend>
          <div className="model-fields">
            {field("KB_CODEX_MODEL")}
            {field("KB_CODEX_REASONING_EFFORT")}
            {field("KB_LLM_MODEL")}
          </div>
          <h2 className="settings-heading">Tasks</h2>
          <div className="model-route" data-task="query">
            <div><strong>Query parsing</strong><small>提取作者、主题、日期等检索条件</small></div>
            <span>{provider}</span><output>{parserOverride || apiModel}{parserOverride && " · Environment"}</output>
          </div>
          {route("answer", "Answer", "根据 Evidence 生成回答")}
          {route("normalize", "Normalize", "将原文整理为笔记和主题卡片")}
          <div className="model-route visual-route">
            <div><strong>Video</strong><small>视频选帧和画面识别 · {provider}</small></div>
            {field("KB_VISUAL_FRAME_SELECTION_MODEL")}
            {field("KB_VISUAL_VISION_MODEL")}
          </div>
          <details className="settings-section" onToggle={e => setConnectionsOpen(e.currentTarget.open)}>
            <summary>Connections <span>API · Bilibili · 知识星球</span></summary>
            <div className="field-pair">{field("KB_LLM_BASE_URL")}{field("KB_LLM_API_KEY")}</div>
            {connectionsOpen && <SourceAuthPanel key={byKey.KB_ZSXQ_ACCESS_TOKEN?.updated_at || "initial"} token={field("KB_ZSXQ_ACCESS_TOKEN")} />}
          </details>
          <details className="settings-section">
            <summary>Advanced <span>API · Retrieval · ASR · 运行参数</span></summary>
            {groups.map(group => (
              <section key={group} className="advanced-group">
                <h3>{group === "LLM" ? "API" : group}</h3>
                {group === "Answer" && <p>API answer model 和 temperature 仅在使用 API 回答时生效。</p>}
                {group === "Embedding" && <p>修改向量模型或维度后需要重建向量索引。</p>}
                <div className="field-pair">{advanced.filter(row => row.group === group).map(row => field(row.key))}</div>
              </section>
            ))}
          </details>
        </fieldset>}
      </section>
    </section>
  );
}

function SourceAuthPanel({ token }: { token: ReactNode }) {
  const [bilibili, setBilibiliStatus] = useState<BilibiliAuthStatus | null>(null);
  const [zsxq, setZsxqStatus] = useState<ZsxqAuthStatus | null>(null);
  const [qrLogin, setQrLogin] = useState<BilibiliQrLogin | null>(null);
  const [qrStatus, setQrStatus] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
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

  return (
    <>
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
            <button className="secondary" onClick={refreshAuthStatuses}>检测</button>
            <button className="secondary accent-action" onClick={startBilibiliLogin}>扫码登录</button>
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
          {token}
          {zsxq?.error && <p className="auth-error">{zsxq.error}</p>}
          <div className="auth-actions">
            <button className="secondary" onClick={refreshAuthStatuses}>检测</button>
          </div>
        </article>
      </section>
      {message && <div className="notice">{message}</div>}
      {error && <div className="error">{error}</div>}
      {qrLogin && <BilibiliQrDialog login={qrLogin} status={qrStatus} onClose={closeBilibiliLogin} />}
    </>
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
