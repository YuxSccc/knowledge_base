import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { BilibiliUpdates } from "./BilibiliUpdates";
import type { AddJob, AddPreset, AddTargetMetadata, NormalizeMode } from "./types";
import { type ConfirmRequest, JsonBlock, EmptyState } from "./controls";
import { formatDate } from "./formatting";

export function AddPage({
  confirmAction,
}: {
  confirmAction: (options: Omit<ConfirmRequest, "resolve">) => Promise<boolean>;
}) {
  const [targets, setTargets] = useState<string[]>([""]);
  const [targetCount, setTargetCount] = useState(1);
  const [normalizeMode, setNormalizeMode] = useState<NormalizeMode>("research");
  const [supportsInsights, setSupportsInsights] = useState(false);
  const [presetLabel, setPresetLabel] = useState("");
  const [presetTarget, setPresetTarget] = useState("");
  const [presets, setPresets] = useState<AddPreset[]>([]);
  const [jobs, setJobs] = useState<AddJob[]>([]);
  const [presetDialogOpen, setPresetDialogOpen] = useState(false);
  const [metadataDialog, setMetadataDialog] = useState<{
    targets: string[];
    pendingTargets: string[];
    metadata: Record<string, AddTargetMetadata>;
    current: string;
  } | null>(null);
  const [fileMetadataDialog, setFileMetadataDialog] = useState<{ files: File[] } | null>(null);
  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [fileUploadMessage, setFileUploadMessage] = useState("");
  const [error, setError] = useState("");
  const [presetError, setPresetError] = useState("");
  const [jobsError, setJobsError] = useState("");
  const [jobsLoadError, setJobsLoadError] = useState("");
  const [jobsRefreshing, setJobsRefreshing] = useState(false);
  const [resumingItems, setResumingItems] = useState<Set<string>>(() => new Set());
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const jobsRequest = useRef<Promise<void> | null>(null);
  const updatedJobs = useRef<Map<string, AddJob> | null>(null);
  const hasActiveJobs = jobs.some(isActiveJob);

  const refreshJobs = useCallback(() => {
    if (jobsRequest.current) return jobsRequest.current;
    const concurrentUpdates = new Map<string, AddJob>();
    updatedJobs.current = concurrentUpdates;
    setJobsRefreshing(true);
    jobsRequest.current = api.addJobs()
      .then((response) => {
        // Keep job updates returned by mutations that raced with this list request.
        const latest = new Map(response.jobs.map((job) => [job.job_id, job]));
        for (const [jobId, job] of concurrentUpdates) {
          const listed = latest.get(jobId);
          if (!listed || job.updated_at >= listed.updated_at) latest.set(jobId, job);
        }
        setJobs([...latest.values()]);
        const supported = response.normalize_modes?.includes("insights") ?? false;
        setSupportsInsights(supported);
        if (!supported) setNormalizeMode("research");
        setJobsLoadError("");
      })
      .catch((err) => setJobsLoadError(String(err)))
      .finally(() => {
        jobsRequest.current = null;
        updatedJobs.current = null;
        setJobsRefreshing(false);
      });
    return jobsRequest.current;
  }, []);

  useEffect(() => {
    void refreshPresets();
    void refreshJobs();
  }, [refreshJobs]);

  useEffect(() => {
    if (!hasActiveJobs) return;
    const timer = window.setInterval(refreshJobs, 2000);
    return () => window.clearInterval(timer);
  }, [hasActiveJobs, refreshJobs]);

  async function refreshPresets() {
    try {
      const response = await api.addPresets();
      setPresets(response.presets);
      setPresetError("");
    } catch (err) {
      setPresetError(String(err));
    }
  }

  function recordJob(job: AddJob) {
    updatedJobs.current?.set(job.job_id, job);
    setJobs((previous) => [job, ...previous.filter((entry) => entry.job_id !== job.job_id)]);
  }

  async function submit(overrideTargets?: string[], overrideMetadata?: Record<string, AddTargetMetadata>) {
    const values = (overrideTargets ?? targets).map((target) => target.trim()).filter(Boolean);
    if (!values.length) return;
    const metadata = overrideMetadata || {};
    const missingTencentMeta = values.filter((target) => isTencentMeetingCurl(target) && !hasTencentMeetingMetadata(metadata[target]));
    if (missingTencentMeta.length) {
      const [current, ...rest] = missingTencentMeta;
      setMetadataDialog({
        targets: values,
        pendingTargets: rest,
        metadata,
        current
      });
      return;
    }
    setError("");
    try {
      recordJob(await api.createAddJob(values, metadata, normalizeMode));
    } catch (err) {
      setError(String(err));
    }
  }

  function uploadFiles(files: File[]) {
    const supported = files.filter(isSupportedLocalUploadFile);
    if (!supported.length) {
      setError("只支持 PDF、Markdown、TXT 和常见视频文件。");
      return;
    }
    setError("");
    setFileMetadataDialog({ files: supported });
  }

  async function submitFileUpload(files: File[], metadata: AddTargetMetadata) {
    setFileUploadMessage(`Uploading ${files.length} file${files.length > 1 ? "s" : ""}...`);
    try {
      const job = await api.createAddFileJob(files, metadata, normalizeMode);
      setFileMetadataDialog(null);
      setFileUploadMessage(`${files.length} 个文件已进入 Add pipeline。`);
      recordJob(job);
    } catch (err) {
      setFileUploadMessage("");
      setError(String(err));
    }
  }

  function handleDrop(event: React.DragEvent<HTMLElement>) {
    event.preventDefault();
    setIsDraggingFile(false);
    const files = Array.from(event.dataTransfer.files || []);
    if (files.length) uploadFiles(files);
  }

  async function savePreset() {
    const label = presetLabel.trim();
    const value = presetTarget.trim();
    if (!label || !value) {
      setPresetError("预设名称和链接都不能为空。");
      return;
    }
    try {
      await api.createPreset(label, value);
      setPresetLabel("");
      setPresetTarget("");
      setPresetDialogOpen(false);
      await refreshPresets();
    } catch (err) {
      setPresetError(String(err));
    }
  }

  async function deletePreset(presetId: string) {
    const confirmed = await confirmAction({
      title: "Delete preset?",
      body: "删除后不会影响已经导入的 item。",
      confirmLabel: "Delete",
      tone: "danger",
    });
    if (!confirmed) return;
    try {
      await api.deletePreset(presetId);
      await refreshPresets();
    } catch (err) {
      setPresetError(String(err));
    }
  }

  async function runPreset(preset: AddPreset) {
    const confirmed = await confirmAction({
      title: `Run ${preset.label}?`,
      body: preset.target.includes("space.bilibili.com/")
        ? "将处理整个预设。只需新增视频时，请取消并使用下方的「Bilibili 更新」。"
        : "该来源会进入 Add pipeline，后台按队列执行。",
      confirmLabel: "Run",
    });
    if (!confirmed) return;
    submit([preset.target]);
  }

  async function cancelJob(jobId: string) {
    setJobsError("");
    try {
      recordJob(await api.cancelAddJob(jobId));
    } catch (err) {
      setJobsError(String(err));
    }
  }

  const blockedResumes = new Set(resumingItems);
  for (const job of jobs) {
    if (job.mode === "resume_item" && isActiveJob(job)) {
      for (const itemId of job.targets) blockedResumes.add(itemId);
    }
  }

  async function resumeItem(itemId: string, stage: string, options?: AddJob["options"]) {
    if (blockedResumes.has(itemId)) return;
    setResumingItems((items) => new Set([...items, itemId]));
    setJobsError("");
    try {
      recordJob(await api.resumeItem(itemId, stage, options));
    } catch (err) {
      setJobsError(String(err));
    } finally {
      setResumingItems((items) => {
        const remaining = new Set(items);
        remaining.delete(itemId);
        return remaining;
      });
    }
  }

  function saveCurrentMetadata(meta: AddTargetMetadata) {
    if (!metadataDialog) return;
    const metadata = { ...metadataDialog.metadata, [metadataDialog.current]: meta };
    const [next, ...rest] = metadataDialog.pendingTargets;
    if (next) {
      setMetadataDialog({ ...metadataDialog, metadata, current: next, pendingTargets: rest });
      return;
    }
    const targetsToSubmit = metadataDialog.targets;
    setMetadataDialog(null);
    submit(targetsToSubmit, metadata);
  }

  function setTargetAt(index: number, value: string) {
    setTargets((previous) => {
      const next = [...previous];
      next[index] = value;
      return next;
    });
  }

  function resizeTargets(count: number) {
    const nextCount = Math.max(1, Math.min(count, 10));
    setTargetCount(nextCount);
    setTargets((previous) => {
      const next = [...previous];
      while (next.length < nextCount) next.push("");
      return next.slice(0, nextCount);
    });
  }

  const jobPanel = (
    <section className="panel job-panel" aria-labelledby="add-pipeline-title">
      <div className="panel-title">
        <span id="add-pipeline-title">Pipeline Status</span>
        <button className="ghost" disabled={jobsRefreshing} onClick={refreshJobs}>Refresh</button>
      </div>
      {jobsLoadError && <div className="error job-panel-error" role="alert">{jobsLoadError}</div>}
      {jobsError && <div className="error job-panel-error" role="alert">{jobsError}</div>}
      <AddJobsView jobs={jobs} onCancel={cancelJob} onResume={resumeItem} blockedResumes={blockedResumes} />
    </section>
  );

  return (
    <section className="add-workspace">
      <div className="add-main-column">
        {jobs.length > 0 && jobPanel}
        <section className="panel add-panel">
          <div className="panel-title">
            <span>Add Source</span>
          </div>
          <div className="add-target-header">
            {supportsInsights && <label className="inline-control">Normalize
              <select value={normalizeMode} onChange={(event) => setNormalizeMode(event.target.value as NormalizeMode)}>
                <option value="research">投研资料</option>
                <option value="insights">观点与经验</option>
              </select>
            </label>}
            <label className="inline-control">Inputs
              <select value={targetCount} onChange={(event) => resizeTargets(Number(event.target.value))}>
                {Array.from({ length: 10 }, (_, index) => index + 1).map((count) => <option key={count} value={count}>{count}</option>)}
              </select>
            </label>
          </div>
          <div
            className={`file-drop-zone ${isDraggingFile ? "active" : ""}`}
            onDragEnter={(event) => {
              event.preventDefault();
              setIsDraggingFile(true);
            }}
            onDragOver={(event) => event.preventDefault()}
            onDragLeave={() => setIsDraggingFile(false)}
            onDrop={handleDrop}
          >
            <div>
              <strong>Drop files here</strong>
              <span>文档或视频会上传后进入 Add pipeline。</span>
            </div>
            <button className="secondary compact" onClick={() => fileInputRef.current?.click()}>Choose files</button>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".pdf,.md,.markdown,.txt,.mp4,.mkv,.mov,.m4v,.webm,.avi,video/*"
              hidden
              onChange={(event) => {
                const files = Array.from(event.target.files || []);
                event.target.value = "";
                if (files.length) uploadFiles(files);
              }}
            />
          </div>
          <div className="target-stack">
            {Array.from({ length: targetCount }, (_, index) => (
              <textarea
                key={index}
                className="add-box"
                value={targets[index] || ""}
                onChange={(event) => setTargetAt(index, event.target.value)}
                placeholder={index === 0
                  ? "粘贴 Bilibili / 小红书 / 知识星球 URL、本地文件路径，或 Chrome DevTools 的 Copy as cURL (bash)。"
                  : `第 ${index + 1} 个来源，留空则跳过。`}
              />
            ))}
          </div>
          <div className="ask-actions">
            <button className="primary" disabled={!targets.some((value) => value.trim())} onClick={() => submit()}>
              Add
            </button>
          </div>
          {error && <div className="error">{error}</div>}
          {presetError && <div className="error">{presetError}</div>}
          {fileUploadMessage && <div className="notice">{fileUploadMessage}</div>}
        </section>

        <section className="panel preset-panel">
          <div className="panel-title">
            <span>Presets</span>
            <button className="ghost" onClick={() => {
              setPresetDialogOpen(true);
              setPresetLabel("");
              setPresetTarget("");
              setPresetError("");
            }}>添加预设</button>
          </div>
          <div className="preset-strip">
            {presets.length === 0 && <span className="preset-empty">暂无预设。添加 B 站作者空间或合集链接后，可在这里订阅更新。</span>}
            {presets.map((preset) => (
              <button className="preset-chip" key={preset.preset_id} onClick={() => runPreset(preset)} title={preset.target}>
                <span>{preset.label}</span>
                <span
                  className="preset-chip-delete"
                  title="删除预设"
                  onClick={(event) => {
                    event.stopPropagation();
                    deletePreset(preset.preset_id);
                  }}
                >
                  ×
                </span>
              </button>
            ))}
          </div>
          {presets.length > 0 && <BilibiliUpdates
            presets={presets}
            mode={normalizeMode}
            activeTargets={new Set(jobs.filter(isActiveJob).flatMap(job => job.targets))}
            confirm={confirmAction}
            onJob={recordJob}
          />}
        </section>

        {!jobs.length && jobPanel}

        {presetDialogOpen && (
          <div className="modal-backdrop" onClick={() => setPresetDialogOpen(false)}>
            <div className="modal-card" onClick={(event) => event.stopPropagation()}>
              <div className="panel-title">
                <span>添加预设</span>
                <button className="mini-danger" onClick={() => setPresetDialogOpen(false)}>×</button>
              </div>
              <div className="modal-body">
                <label>预设名
                  <input
                    className="input"
                    value={presetLabel}
                    onChange={(event) => setPresetLabel(event.target.value)}
                    placeholder="例如：常看的作者空间"
                  />
                </label>
                <label>链接或 add 内容
                  <textarea
                    className="modal-textarea"
                    value={presetTarget}
                    onChange={(event) => setPresetTarget(event.target.value)}
                    placeholder="粘贴稳定 URL，例如 B站空间页或知识星球 group URL"
                  />
                </label>
                <div className="modal-actions">
                  <button className="ghost" onClick={() => setPresetDialogOpen(false)}>取消</button>
                  <button className="primary" disabled={!presetLabel.trim() || !presetTarget.trim()} onClick={savePreset}>保存</button>
                </div>
              </div>
            </div>
          </div>
        )}
        {metadataDialog && (
          <TencentMeetingMetaDialog
            key={metadataDialog.pendingTargets.length}
            target={metadataDialog.current}
            onCancel={() => setMetadataDialog(null)}
            onSave={saveCurrentMetadata}
          />
        )}
        {fileMetadataDialog && (
          <FileMetadataDialog
            files={fileMetadataDialog.files}
            onCancel={() => setFileMetadataDialog(null)}
            onSave={(metadata) => submitFileUpload(fileMetadataDialog.files, metadata)}
          />
        )}
      </div>
    </section>
  );
}

function FileMetadataDialog(props: {
  files: File[];
  onCancel: () => void;
  onSave: (metadata: AddTargetMetadata) => void;
}) {
  const [displayTitle, setDisplayTitle] = useState("");
  const containsVideo = props.files.some(isLocalVideoUploadFile);
  const canUseParsedTitle = !containsVideo;
  const [titleMode, setTitleMode] = useState<"parsed" | "manual" | "filename" | "normalize">(
    () => canUseParsedTitle ? "parsed" : "filename"
  );
  const [organizationName, setOrganizationName] = useState("");
  const [authorName, setAuthorName] = useState("");
  const isSingleFile = props.files.length === 1;
  const filenameTitle = isSingleFile ? fileStem(props.files[0].name) : "";
  const titleInputValue = titleMode === "filename" ? filenameTitle : titleMode === "manual" ? displayTitle : "";
  const titleInputPlaceholder = titleMode === "filename"
    ? "使用文件名"
    : titleMode === "normalize"
      ? "Normalize 后使用模型生成的标题"
      : titleMode === "parsed"
        ? "使用 PDF / Markdown 内部标题"
        : "输入标题";
  return (
    <div className="modal-backdrop" onClick={props.onCancel}>
      <div className="modal-card" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>文件信息</span>
          <button className="mini-danger" onClick={props.onCancel}>×</button>
        </div>
        <div className="modal-body">
          <p className="modal-help file-modal-help">
            {props.files.length} 个文件会使用上传时间作为发布时间。
            {canUseParsedTitle
              ? "标题可用文档内标题、文件名、手动输入或 Normalize 后标题。"
              : "视频默认使用文件名，也可手动填写或在 Normalize 后使用模型标题。"}
          </p>
          <div className="upload-file-list">
            {props.files.slice(0, 5).map((file) => <span key={`${file.name}-${file.size}`}>{file.name}</span>)}
            {props.files.length > 5 && <span>还有 {props.files.length - 5} 个文件</span>}
          </div>
          <label>标题来源
            <div className="segmented-control">
              {canUseParsedTitle && <button className={titleMode === "parsed" ? "active" : ""} onClick={() => setTitleMode("parsed")} type="button">文档标题</button>}
              <button className={titleMode === "filename" ? "active" : ""} onClick={() => setTitleMode("filename")} type="button">文件名</button>
              <button className={titleMode === "normalize" ? "active" : ""} onClick={() => setTitleMode("normalize")} type="button">Normalize 标题</button>
              {isSingleFile && <button className={titleMode === "manual" ? "active" : ""} onClick={() => setTitleMode("manual")} type="button">手动填写</button>}
            </div>
          </label>
          {isSingleFile && (
            <label>标题
              <input
                className="input"
                value={titleInputValue}
                onChange={(event) => setDisplayTitle(event.target.value)}
                placeholder={titleInputPlaceholder}
                disabled={titleMode !== "manual"}
              />
            </label>
          )}
          <label>作者 / 机构作者
            <input
              className="input"
              value={authorName}
              onChange={(event) => setAuthorName(event.target.value)}
              placeholder="可选，用于 Library 过滤和查询"
            />
          </label>
          <label>组织
            <input
              className="input"
              value={organizationName}
              onChange={(event) => setOrganizationName(event.target.value)}
              placeholder="可选，例如券商、研究团队或知识来源"
            />
          </label>
          <div className="modal-actions">
            <button className="ghost" onClick={props.onCancel}>取消</button>
            <button
              className="primary"
              onClick={() => props.onSave({
                display_title: isSingleFile && titleMode === "manual" ? displayTitle.trim() : "",
                title_mode: titleMode,
                author_name: authorName.trim(),
                organization_name: organizationName.trim()
              })}
            >
              继续导入
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function isLocalVideoUploadFile(file: File) {
  return /\.(avi|m4v|mkv|mov|mp4|webm)$/i.test(file.name);
}

function isSupportedLocalUploadFile(file: File) {
  return /\.(avi|m4v|mkv|mov|mp4|webm|pdf|md|markdown|txt)$/i.test(file.name);
}

function TencentMeetingMetaDialog(props: {
  target: string;
  onCancel: () => void;
  onSave: (metadata: AddTargetMetadata) => void;
}) {
  const [displayTitle, setDisplayTitle] = useState("");
  const [organizationName, setOrganizationName] = useState("");
  const [authorName, setAuthorName] = useState("");
  const filename = extractTencentMeetingFilename(props.target);
  return (
    <div className="modal-backdrop" onClick={props.onCancel}>
      <div className="modal-card" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>腾讯会议信息</span>
          <button className="mini-danger" onClick={props.onCancel}>×</button>
        </div>
        <div className="modal-body">
          <p className="modal-help">
            这类来源无法从临时下载链接稳定获取标题和作者。请补充元数据，避免导入后显示 unknown。
            {filename && <><br />检测到文件：{filename}</>}
          </p>
          <label>标题标记
            <input className="input" value={displayTitle} onChange={(event) => setDisplayTitle(event.target.value)} placeholder="例如：周会、内部分享、访谈" />
          </label>
          <label>作者 / 主讲人
            <input className="input" value={authorName} onChange={(event) => setAuthorName(event.target.value)} placeholder="用于 Library 过滤和查询 parser" />
          </label>
          <label>组织
            <input className="input" value={organizationName} onChange={(event) => setOrganizationName(event.target.value)} placeholder="可选，用于 organization filter" />
          </label>
          <div className="modal-actions">
            <button className="ghost" onClick={props.onCancel}>取消</button>
            <button
              className="primary"
              disabled={!displayTitle.trim() && !authorName.trim() && !organizationName.trim()}
              onClick={() => props.onSave({
                display_title: displayTitle.trim(),
                author_name: authorName.trim(),
                organization_name: organizationName.trim()
              })}
            >
              继续导入
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function isActiveJob(job: AddJob) {
  return ["running", "pending", "queued"].includes(job.status);
}

function jobPriority(job: AddJob) {
  if (job.status === "running") return 0;
  return isActiveJob(job) ? 1 : 2;
}

function AddJobsView({ jobs, onCancel, onResume, blockedResumes }: {
  jobs: AddJob[];
  onCancel: (jobId: string) => void;
  onResume: (itemId: string, stage: string, options?: AddJob["options"]) => void;
  blockedResumes: Set<string>;
}) {
  if (!jobs.length) {
    return <EmptyState text="暂无任务" />;
  }
  const orderedJobs = [...jobs].sort((left, right) =>
    jobPriority(left) - jobPriority(right) || right.created_at.localeCompare(left.created_at)
  );
  return (
    <div className="job-list">
      {orderedJobs.slice(0, 8).map((job) => (
        <article key={job.job_id} className={`job-card ${job.status}`}>
          <header>
            <div>
              <strong>{job.status.charAt(0).toUpperCase() + job.status.slice(1).replaceAll("_", " ")}</strong>
              <span>
                {job.current_target_index > 0
                  ? `Source ${job.current_target_index} of ${job.targets.length}`
                  : `${job.targets.length} ${job.targets.length === 1 ? "source" : "sources"}`}
                {" · "}{formatDate(job.created_at)}
                {job.normalize_mode === "insights" && " · 观点与经验"}
              </span>
            </div>
            <div className="job-card-actions">
              {isActiveJob(job) && (
                <button className="ghost compact" disabled={job.cancel_requested}
                  title={job.status === "running" ? "当前操作完成后停止，不会启动下一条资料或下一阶段" : "取消排队"}
                  onClick={() => onCancel(job.job_id)}>
                  {job.cancel_requested ? "Canceling…" : "Cancel"}
                </button>
              )}
              <small>{job.job_id.slice(0, 8)}</small>
            </div>
          </header>
          <p className="job-target" title={job.current_target || job.targets[0]}>
            {formatJobTarget(job.current_target || job.targets[0])}
          </p>
          <JobProgress job={job} onResume={onResume} blockedResumes={blockedResumes} />
          {!!job.errors?.length && (
            <details className="job-logs">
              <summary>Errors</summary>
              <pre>{job.errors.map((error) => `${error.target}: ${error.error}`).join("\n")}</pre>
            </details>
          )}
          <details className="job-logs">
            <summary>Logs</summary>
            <pre>{(job.logs || []).slice(-40).join("\n")}</pre>
          </details>
          {!!job.results?.length && (
            <details className="job-logs">
              <summary>Results</summary>
              <JsonBlock data={job.results} />
            </details>
          )}
        </article>
      ))}
    </div>
  );
}

function JobProgress({ job, onResume, blockedResumes }: {
  job: AddJob;
  onResume: (itemId: string, stage: string, options?: AddJob["options"]) => void;
  blockedResumes: Set<string>;
}) {
  const { counts, items, active } = jobProgress(job);
  const failures = items.filter((item) => item.status === "failed");
  return (
    <div className="job-progress">
      {active && <p className="job-active-step" role="status">{active}</p>}
      {!!items.length && (
        <div className="job-progress-counts">
          <progress aria-label="Item progress" value={items.length - counts.remaining} max={items.length} />
          <div>
            <span>{counts.completed} completed</span>
            <span className={counts.failed ? "job-failed-count" : undefined}>{counts.failed} failed</span>
            {counts.skipped > 0 && <span>{counts.skipped} skipped</span>}
            <span>{counts.remaining} remaining</span>
          </div>
        </div>
      )}
      {!!failures.length && (
        <details className="job-logs job-failures" open={failures.length <= 3}>
          <summary>Failed items ({failures.length})</summary>
          <ul>
            {failures.map(({ key, label, error, resumeId, stage }) => (
              <li key={key}>
                <div>
                  <strong>{label}</strong>
                  <p>{error}</p>
                </div>
                {resumeId && (
                  <button
                    className="secondary compact"
                    disabled={blockedResumes.has(resumeId)}
                    onClick={() => onResume(resumeId, stage ?? "extract", job.options)}
                  >Resume item</button>
                )}
              </li>
            ))}
          </ul>
          {failures.some((item) => !item.resumeId) && <a href="#library">Library</a>}
        </details>
      )}
      {!failures.length && job.errors?.length > 0 && <a href="#library">Library</a>}
    </div>
  );
}

type JobProgressItem = {
  key: string;
  label: string;
  status: "completed" | "failed" | "remaining" | "skipped";
  error?: string;
  resumeId?: string;
  stage?: string;
};

const stepLabels: Record<string, string> = {
  add: "Add", retry_download: "Download", extract: "Extract", normalize: "Normalize", classify_series: "Series", index: "Index",
};

function jobProgress(job: AddJob) {
  const items = new Map<string, JobProgressItem>();
  const steps = job.steps?.length ? job.steps : (job.results || []).flatMap((target) =>
    target.steps?.length ? target.steps : [{ name: "add", result: target.add_results }]
  );
  const lastStage = ["index", "classify_series", "normalize", "extract"]
    .find((name) => job.options?.[name] !== false) ?? "retry_download";
  let active = "";

  for (const step of steps) {
    const stage = stepLabels[step.name] || step.name;
    if (step.name === "add" && Array.isArray(step.result)) {
      for (const row of step.result) {
        const itemId = typeof row.item_id === "string" ? row.item_id : "";
        const failed = ["failed", "rejected", "blocked", "unavailable", "skipped_unavailable"].includes(row.status);
        if (!itemId && !failed) continue;
        const skipped = row.status === "ignored" || (
          row.status === "skipped" && !["already_ingested", "duplicate_content_sha256"].includes(row.reason)
        );
        const key = itemId || `source:${row.source_url || items.size}`;
        items.set(key, {
          key,
          label: row.title || itemId || row.source_url || "Source",
          status: failed ? "failed" : skipped ? "skipped" : "remaining",
          error: row.error || row.error_text || row.reason || row.status,
          resumeId: itemId && ["failed", "unavailable"].includes(row.status) ? itemId : undefined,
        });
      }
    }

    const itemId = typeof step.item_id === "string" ? step.item_id : "";
    if (itemId) {
      const label = items.get(itemId)?.label || itemId;
      const failed = step.status === "failed";
      items.set(itemId, {
        key: itemId,
        label,
        status: failed ? "failed" : step.status === "succeeded" && step.name === lastStage ? "completed" : "remaining",
        error: failed ? `${stage} · ${step.error || "Failed"}` : undefined,
        resumeId: failed ? itemId : undefined,
        stage: step.name,
      });
    }
    if (job.status === "running" && step.status === "running") {
      active = itemId ? `${stage} · ${items.get(itemId)?.label}` : `${stage} · Discovering and ingesting source`;
    }
  }
  const counts = { completed: 0, failed: 0, remaining: 0, skipped: 0 };
  for (const item of items.values()) counts[item.status]++;
  return { items: [...items.values()], counts, active };
}

function formatJobTarget(value: string | undefined) {
  const target = String(value || "").trim();
  if (!target) return "waiting";
  const itemMatch = target.match(/^(item_)([a-f0-9]{8,})$/);
  if (itemMatch) return `item · ${itemMatch[2].slice(0, 6)}…${itemMatch[2].slice(-4)}`;
  if (target.length <= 72) return target;
  return `${target.slice(0, 42)}…${target.slice(-18)}`;
}

function isTencentMeetingCurl(value: string) {
  const text = value.trim();
  return /^curl\s+/i.test(text) && (text.includes("meeting.tencent.com") || text.includes(".cos.meeting.tencent.com/") || text.includes("TM-"));
}

function fileStem(name: string) {
  return name.replace(/\.[^.]+$/, "");
}

function hasTencentMeetingMetadata(metadata: AddTargetMetadata | undefined) {
  return Boolean(metadata && (metadata.display_title || metadata.author_name || metadata.organization_name));
}

function extractTencentMeetingFilename(value: string) {
  const match = value.match(/TM-\d{14}-\d+-recording-\d+(?:_[A-Za-z0-9_-]+)?\.mp4/i);
  return match ? match[0] : "";
}
