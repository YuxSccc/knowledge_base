import React, { useEffect, useRef, useState } from "react";

export type ConfirmRequest = {
  title: string;
  body?: string;
  confirmLabel?: string;
  tone?: "default" | "danger";
  resolve: (confirmed: boolean) => void;
};

export function ConfirmDialog({
  request,
  onClose,
}: {
  request: ConfirmRequest;
  onClose: (confirmed: boolean) => void;
}) {
  return (
    <div className="modal-backdrop" onClick={() => onClose(false)}>
      <div className="modal-card confirm-modal" onClick={(event) => event.stopPropagation()}>
        <div className="panel-title">
          <span>{request.title}</span>
          <button className="mini-danger" onClick={() => onClose(false)}>×</button>
        </div>
        {request.body && <p className="confirm-body">{request.body}</p>}
        <div className="modal-actions padded">
          <button className="ghost" onClick={() => onClose(false)}>Cancel</button>
          <button
            className={request.tone === "danger" ? "danger" : "primary"}
            onClick={() => onClose(true)}
          >
            {request.confirmLabel || "Confirm"}
          </button>
        </div>
      </div>
    </div>
  );
}

export function ComboInput({
  ariaLabel,
  value,
  onChange,
  suggestions,
  placeholder = "",
  type = "text",
  readOnly = false,
  onSelect,
  onKeyDown,
  onBlur,
}: {
  value: string;
  onChange: (value: string) => void;
  ariaLabel?: string;
  suggestions?: string[];
  placeholder?: string;
  type?: string;
  readOnly?: boolean;
  onSelect?: (value: string) => void;
  onKeyDown?: (event: React.KeyboardEvent<HTMLInputElement>) => void;
  onBlur?: (event: React.FocusEvent<HTMLInputElement>) => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLSpanElement | null>(null);
  const options = uniqueSorted(suggestions || []);
  const hasSuggestions = options.length > 0;

  useEffect(() => {
    if (!open) return;
    function closeOnOutsideClick(event: MouseEvent) {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    }
    window.addEventListener("mousedown", closeOnOutsideClick);
    return () => window.removeEventListener("mousedown", closeOnOutsideClick);
  }, [open]);

  function choose(nextValue: string) {
    onChange(nextValue);
    onSelect?.(nextValue);
    setOpen(false);
  }

  return (
    <span ref={rootRef} className={`combo-input ${open ? "open" : ""}`}>
      <input
        className="input"
        aria-label={ariaLabel}
        type={type}
        value={value}
        placeholder={placeholder}
        readOnly={readOnly}
        onChange={(event) => onChange(event.target.value)}
        onFocus={() => undefined}
        onKeyDown={(event) => {
          if (event.key === "Escape") setOpen(false);
          onKeyDown?.(event);
        }}
        onBlur={onBlur}
        autoComplete="off"
      />
      {hasSuggestions && (
        <button
          type="button"
          className="combo-trigger"
          aria-label="Open suggestions"
          aria-expanded={open}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => setOpen(!open)}
        >
          ▾
        </button>
      )}
      {open && hasSuggestions && (
        <span className="combo-menu">
          {options.map((option) => (
            <button
              type="button"
              className={value === option ? "active" : ""}
              key={option}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(option)}
            >
              {option}
            </button>
          ))}
        </span>
      )}
    </span>
  );
}

export function TokenPicker({
  label,
  values,
  candidates,
  onChange,
  placeholder,
}: {
  label: string;
  values: string[];
  candidates: string[];
  onChange: (values: string[]) => void;
  placeholder: string;
}) {
  const [draft, setDraft] = useState("");
  function addTokens(raw: string) {
    const next = raw
      .split(/[\n,，]/)
      .map((part) => part.trim())
      .filter(Boolean);
    if (!next.length) return;
    onChange(uniqueSorted([...values, ...next]));
    setDraft("");
  }
  return (
    <div className="token-picker-field">
      <span>{label}</span>
      <div className="token-picker">
        <div className="token-list">
          {values.map((value) => (
            <button
              className="token-chip"
              key={value}
              onClick={() => onChange(values.filter((item) => item !== value))}
              title="移除"
            >
              {value}<span>×</span>
            </button>
          ))}
          {!values.length && <span className="token-empty">Any</span>}
        </div>
        <div className="token-entry">
          <ComboInput
            value={draft}
            placeholder={placeholder}
            suggestions={candidates}
            onChange={setDraft}
            onSelect={(value) => addTokens(value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                addTokens(draft);
              }
            }}
            onBlur={() => addTokens(draft)}
          />
          <button className="ghost compact" onClick={() => addTokens(draft)}>Add</button>
        </div>
      </div>
    </div>
  );
}

export function Badge({ children, tone }: { children: React.ReactNode; tone?: "good" | "warn" | "danger" }) {
  return <span className={`badge ${tone || ""}`}>{children}</span>;
}

export function JsonBlock({ data }: { data: unknown }) {
  return <pre className="json-block">{JSON.stringify(data, null, 2)}</pre>;
}

export function EmptyState({ text }: { text: string }) {
  return <div className="empty-state">{text}</div>;
}

export function uniqueSorted(values: string[]) {
  return Array.from(new Set(values.map((value) => value.trim()).filter(Boolean)))
    .sort((a, b) => a.localeCompare(b, "zh-CN"));
}
