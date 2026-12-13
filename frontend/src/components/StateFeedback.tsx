"use client";

import React from "react";
import { AlertTriangle, CheckCircle2, Info, Inbox } from "lucide-react";
import { isSafeExternalHttpUrl } from "@/lib/api";
import type {
  AuthoritativeProvenanceStatus,
  EvidenceType,
  EvidenceVerificationStatus,
  InvestigationStatus,
} from "@/lib/types";

export function LoadingSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="card" aria-busy="true" aria-label="Loading content">
      {Array.from({ length: rows }).map((_, i) => (
        <div
          key={i}
          className="skeleton"
          style={{ width: i === 0 ? "42%" : i === rows - 1 ? "68%" : "96%" }}
        />
      ))}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="card fade-in" style={{ textAlign: "center", padding: "38px 24px" }}>
      <div
        style={{
          width: 44,
          height: 44,
          borderRadius: 12,
          background: "var(--surface-muted)",
          border: "1px solid var(--border)",
          color: "var(--text-soft)",
          display: "inline-flex",
          alignItems: "center",
          justifyContent: "center",
          marginBottom: 12,
        }}
      >
        <Inbox size={20} aria-hidden="true" />
      </div>
      <h3 style={{ margin: "0 0 6px", fontSize: 16, fontWeight: 700 }}>{title}</h3>
      <p style={{ margin: "0 auto 16px", maxWidth: 520, color: "var(--text-muted)", fontSize: 13.5 }}>
        {description}
      </p>
      {action}
    </div>
  );
}

export function ErrorBanner({
  title = "Backend Request Failed",
  message,
  code,
  onRetry,
}: {
  title?: string;
  message: string;
  code?: string;
  onRetry?: () => void;
}) {
  return (
    <div role="alert" className="banner banner-danger fade-in">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
        <div style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
          <div>
            <strong>{title}</strong>
            {code ? <span className="mono" style={{ marginLeft: 8 }}>[{code}]</span> : null}
            <div style={{ marginTop: 4 }}>{message}</div>
          </div>
        </div>
        {onRetry ? (
          <button type="button" className="btn btn-sm" onClick={onRetry}>
            Retry
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function InfoBanner({
  title,
  children,
  tone = "info",
}: {
  title?: string;
  children: React.ReactNode;
  tone?: "info" | "warning" | "success";
}) {
  const Icon = tone === "success" ? CheckCircle2 : tone === "warning" ? AlertTriangle : Info;
  return (
    <div className={`banner banner-${tone} fade-in`} style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
      <Icon size={17} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
      <div>
        {title ? <strong style={{ marginRight: 6 }}>{title}</strong> : null}
        {children}
      </div>
    </div>
  );
}

export function StatusBadge({ status }: { status: InvestigationStatus | string }) {
  let cls = "badge badge-neutral";
  if (status === "COMPLETED") cls = "badge badge-success";
  else if (status === "FAILED" || status === "CANCELLED") cls = "badge badge-danger";
  else if (
    status === "AWAITING_HUMAN_REVIEW" ||
    status === "AWAITING_APPROVAL" ||
    status === "NEEDS_MORE_EVIDENCE"
  ) {
    cls = "badge badge-warning";
  } else if (status === "EXECUTING" || status === "VERIFYING" || status === "AUDITING" || status === "PLANNED") {
    cls = "badge badge-info";
  }
  return <span className={cls}>{status}</span>;
}

export function EvidenceTypeBadge({ type }: { type: EvidenceType | string }) {
  let cls = "badge badge-neutral";
  if (type === "HUMAN") cls = "badge badge-success";
  else if (type === "CONFLICT") cls = "badge badge-danger";
  else if (type === "MISSING" || type === "HYP") cls = "badge badge-warning";
  else if (type === "OBS" || type === "CALC" || type === "DOC") cls = "badge badge-info";
  return <span className={cls}>{type}</span>;
}

export function VerificationBadge({ status }: { status: EvidenceVerificationStatus | string }) {
  let cls = "badge badge-neutral";
  if (status === "VERIFIED") cls = "badge badge-success";
  else if (status === "CONTRADICTED") cls = "badge badge-danger";
  else if (status === "MISSING" || status === "UNVERIFIED") cls = "badge badge-warning";
  return <span className={cls}>{status}</span>;
}

export function ProvenanceBadge({
  status,
  labelPrefix = "Provenance",
}: {
  status: AuthoritativeProvenanceStatus | string | null | undefined;
  labelPrefix?: string;
}) {
  const normalized = status || "UNAVAILABLE";
  let cls = "badge badge-neutral";
  if (normalized === "REAL") cls = "badge badge-info";
  else if (normalized === "SYNTHETIC") cls = "badge badge-warning";
  else if (normalized === "CONFLICTING") cls = "badge badge-danger";
  else if (normalized === "UNKNOWN") cls = "badge badge-warning";
  return (
    <span className={cls}>
      {labelPrefix}: {normalized}
    </span>
  );
}

export function SafeExternalLink({ url, label }: { url?: string | null; label?: string }) {
  if (!url) return <span style={{ color: "var(--text-soft)" }}>No external URL</span>;
  if (!isSafeExternalHttpUrl(url)) {
    return (
      <span className="mono" title="Unsafe or non-public URL blocked from clickable linking">
        [Blocked unsafe reference: {url}]
      </span>
    );
  }
  return (
    <a href={url} target="_blank" rel="noopener noreferrer">
      {label || url}
    </a>
  );
}

export function ConfirmActionModal({
  open,
  title,
  description,
  children,
  confirmLabel = "Confirm",
  danger = false,
  busy = false,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  title: string;
  description: string;
  children?: React.ReactNode;
  confirmLabel?: string;
  danger?: boolean;
  busy?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  if (!open) return null;
  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="confirm-modal-title">
      <div className="modal-panel">
        <h3 id="confirm-modal-title" style={{ margin: "0 0 8px", fontSize: 17, fontWeight: 700 }}>
          {title}
        </h3>
        <p style={{ margin: "0 0 14px", color: "var(--text-muted)", lineHeight: 1.55 }}>{description}</p>
        {children ? <div style={{ marginBottom: 16 }}>{children}</div> : null}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
          <button type="button" className="btn" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className={`btn ${danger ? "btn-danger" : "btn-primary"}`}
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? "Submitting..." : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
