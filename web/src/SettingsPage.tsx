import { useEffect, useMemo, useState } from "react";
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

export function SettingsPage() {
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
