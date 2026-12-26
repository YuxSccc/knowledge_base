import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { ConfirmRequest } from "./controls";
import type { AddJob, AddPreset, BilibiliSubscription, NormalizeMode } from "./types";

type Props = {
  presets: AddPreset[];
  activeTargets: Set<string>;
  mode: NormalizeMode;
  onJob: (job: AddJob) => void;
  confirm: (request: Omit<ConfirmRequest, "resolve">) => Promise<boolean>;
};

function checkedAt(time: string) {
  return new Date(time).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

export function BilibiliUpdates(props: Props) {
  const [subscriptions, setSubscriptions] = useState<BilibiliSubscription[]>([]);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    const id = ++generation.current;
    try {
      const data = await api.subscriptions();
      if (id === generation.current) {
        setSubscriptions(data.subscriptions);
        setError("");
      }
    } catch (err) {
      if (id === generation.current) setError(String(err));
    }
  }, []);

  // Recheck after a job leaves the queue. The server filters out videos already imported.
  const presetIds = props.presets.map(p => p.preset_id).join(",");
  const activeCount = props.activeTargets.size;
  useEffect(() => {
    if (presetIds) void refresh();
    return () => { generation.current++; };
  }, [presetIds, activeCount, refresh]);

  const checking = subscriptions.some(s => s.checking);
  const enabled = subscriptions.some(s => s.enabled);
  useEffect(() => {
    if (!enabled) return;
    const timer = window.setInterval(refresh, checking ? 1800 : 60000);
    return () => window.clearInterval(timer);
  }, [enabled, checking, refresh]);

  function update(next: BilibiliSubscription) {
    generation.current++;
    setSubscriptions(rows => rows.map(s => s.preset_id === next.preset_id ? next : s));
    setError("");
  }

  const visible = subscriptions.filter(s => props.presets.some(p => p.preset_id === s.preset_id));
  if (!visible.length && !error) return null;
  return (
    <section className="bili-updates" aria-label="Bilibili 更新">
      <div className="bili-heading"><strong>Bilibili 更新</strong>
        <span>首次记录现有视频，之后每 6 小时检查。仅导入手动勾选的内容。</span>
      </div>
      {error && <div className="error" role="alert">{error} <button className="ghost" onClick={refresh}>重试</button></div>}
      {visible.map(sub => (
        <SubscriptionRow key={sub.preset_id} {...props} sub={sub} update={update} />
      ))}
    </section>
  );
}

function SubscriptionRow({ presets, activeTargets, mode, onJob, confirm, sub, update }:
  Props & { sub: BilibiliSubscription; update: (next: BilibiliSubscription) => void }) {
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const preset = presets.find(p => p.preset_id === sub.preset_id)!;
  const available = sub.pending.filter(v => !activeTargets.has(v.url));
  const chosen = available.filter(v => selected.includes(v.id));
  const modeLabel = mode === "insights" ? "观点与经验" : "投研资料";

  async function act(operation: "toggle" | "check" | "dismiss" | "import") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (operation === "import" || operation === "dismiss") {
        if (!chosen.length) return;
        const importing = operation === "import";
        const accepted = await confirm({
          title: importing ? "导入所选视频？" : "忽略所选视频？",
          body: importing
            ? [preset.label, "将按「" + modeLabel + "」处理 " + chosen.length + " 条视频。"].join(" · ")
            : "这 " + chosen.length + " 条视频以后不会再出现在本订阅中，仍可用视频链接导入。",
          confirmLabel: importing ? "确认导入" : "确认忽略",
        });
        if (!accepted) return;
        if (importing) {
          onJob(await api.createAddJob(chosen.map(v => v.url), {}, mode));
        } else {
          update(await api.dismissSubscriptionVideos(sub.preset_id, chosen.map(v => v.id)));
        }
        setSelected([]);
      } else if (operation === "check") {
        update(await api.checkSubscription(sub.preset_id));
      } else {
        update(await api.setSubscription(sub.preset_id, !sub.enabled));
        setSelected([]);
      }
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  const status = sub.checking ? (sub.initialized ? "正在检查…" : "正在记录现有视频…")
    : !sub.enabled ? (sub.initialized ? "已暂停" : "未订阅")
    : sub.error ? "检查失败" : sub.pending.length ? sub.pending.length + " 条待选" : "暂无更新";
  return (
    <div className="bili-row">
      <div className="bili-line">
        <div className="bili-title">
          <strong>{preset.label}</strong>
          <span>{preset.target.includes("/lists/") ? "合集" : "作者空间"}</span>
          <span aria-live="polite">{status}</span>
          {sub.last_checked_at && <span>上次检查 {checkedAt(sub.last_checked_at)}</span>}
        </div>
        <div className="bili-actions">
          {sub.enabled && <button className="ghost" disabled={busy || sub.checking} onClick={() => act("check")}>立即检查</button>}
          <button className={sub.enabled ? "ghost" : "secondary compact"} disabled={busy}
            onClick={() => act("toggle")}>{sub.enabled ? "暂停订阅" : "订阅更新"}</button>
        </div>
      </div>
      {(error || (sub.enabled && sub.error)) && <div role="alert" className="error">{error || sub.error}</div>}
      {sub.enabled && sub.pending.length > 0 && <>
        <div className="bili-list">
          {sub.pending.map(video => {
            const queued = activeTargets.has(video.url);
            return <div className="bili-video" key={video.id}>
              <label>
                <input type="checkbox" disabled={busy || queued} checked={!queued && selected.includes(video.id)}
                  onChange={e => setSelected(e.target.checked ? [...selected, video.id] : selected.filter(id => id !== video.id))} />
                {video.title}
              </label>
              {queued && <span>已在队列中</span>}
              {video.published_at && <time dateTime={video.published_at}>{new Date(video.published_at).toLocaleDateString("zh-CN")}</time>}
              <a href={video.url} target="_blank" rel="noreferrer">查看视频 ↗</a>
            </div>;
          })}
        </div>
        <div className="bili-line">
          <span>Normalize · {modeLabel}</span>
          <div className="bili-actions">
            <button className="ghost" disabled={busy || !chosen.length} onClick={() => act("dismiss")}>忽略所选</button>
            <button className="primary" disabled={busy || !chosen.length} onClick={() => act("import")}>
              导入所选 ({chosen.length})
            </button>
          </div>
        </div>
      </>}
    </div>
  );
}
