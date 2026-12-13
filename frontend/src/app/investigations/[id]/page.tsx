"use client";

import React, { use, useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  ArrowLeft,
  CheckCircle2,
  Database,
  FileText,
  History,
  Map as MapIcon,
  Play,
  Satellite,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type {
  AuthoritativeProvenanceSummary,
  EvidenceRecord,
  InvestigationProgressResponse,
  InvestigationStateSnapshot,
} from "@/lib/types";
import {
  ConfirmActionModal,
  ErrorBanner,
  LoadingSkeleton,
  ProvenanceBadge,
  StatusBadge,
} from "@/components/StateFeedback";
import { GeoInvestigationMap } from "@/components/GeoInvestigationMap";
import { SatelliteIntelligenceView } from "@/components/SatelliteIntelligenceView";
import { EvidenceLedgerView } from "@/components/EvidenceLedgerView";
import { AgentActivityView } from "@/components/AgentActivityView";
import { AuditorFindingsView } from "@/components/AuditorFindingsView";
import { HumanReviewConsole } from "@/components/HumanReviewConsole";
import { ReportViewer } from "@/components/ReportViewer";
import { AuditHistoryView } from "@/components/AuditHistoryView";

type TabId =
  | "map"
  | "satellite"
  | "evidence"
  | "agents"
  | "auditor"
  | "reviews"
  | "report"
  | "audit";

const LIFECYCLE_STAGES = [
  "CREATED",
  "PLANNED",
  "EXECUTING",
  "VERIFYING",
  "AUDITING",
  "AWAITING_HUMAN_REVIEW",
  "COMPLETED",
] as const;

export default function InvestigationDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [snapshot, setSnapshot] = useState<InvestigationStateSnapshot | null>(null);
  const [progress, setProgress] = useState<InvestigationProgressResponse | null>(null);
  const [provenance, setProvenance] = useState<AuthoritativeProvenanceSummary | null>(null);
  const [observations, setObservations] = useState<EvidenceRecord[]>([]);
  const [changes, setChanges] = useState<EvidenceRecord[]>([]);
  const [tab, setTab] = useState<TabId>("map");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiClientError | null>(null);

  const [runBusy, setRunBusy] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelReason, setCancelReason] = useState("Stopped by human investigator");
  const [cancelValidationError, setCancelValidationError] = useState<string | null>(null);
  const [opBanner, setOpBanner] = useState<{ kind: "success" | "danger"; text: string } | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [snap, obsRes, chgRes, progRes, provRes] = await Promise.all([
        defaultApiClient.getInvestigation(id),
        defaultApiClient.getObservations(id),
        defaultApiClient.getChanges(id),
        defaultApiClient.getProgress(id).catch(() => null),
        defaultApiClient.getProvenance(id).catch(() => null),
      ]);
      setSnapshot(snap);
      setObservations(obsRes.records);
      setChanges(chgRes.records);
      setProgress(progRes);
      setProvenance(provRes || chgRes.provenance || obsRes.provenance || null);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load investigation details."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  const handleRunWorkflow = async () => {
    if (!snapshot) return;
    setRunBusy(true);
    setOpBanner(null);
    try {
      const start =
        snapshot.investigation.scope.requested_start_date || "2025-01-01T00:00:00Z";
      const end =
        snapshot.investigation.scope.requested_end_date || "2025-12-31T23:59:59Z";
      const res = await defaultApiClient.runInvestigation(id, {
        start_date: start,
        end_date: end,
      });
      setOpBanner({
        kind: "success",
        text: `Workflow completed with backend state: ${String(res.final_state || "UPDATED")}.`,
      });
      await load();
    } catch (err) {
      setOpBanner({
        kind: "danger",
        text:
          err instanceof ApiClientError
            ? `[${err.code} HTTP ${err.status}] ${err.message}`
            : "Workflow run failed.",
      });
    } finally {
      setRunBusy(false);
    }
  };

  const handleConfirmCancel = async () => {
    const cleanedReason = cancelReason.trim();
    if (!cleanedReason) {
      setCancelValidationError("Cancellation reason is required and cannot be blank.");
      return;
    }
    setCancelValidationError(null);
    setRunBusy(true);
    try {
      await defaultApiClient.cancelInvestigation(id, {
        actor: "human-investigator",
        reason: cleanedReason,
      });
      setCancelOpen(false);
      setOpBanner({ kind: "success", text: `Investigation cancelled on backend: ${cleanedReason}` });
      await load();
    } catch (err) {
      setOpBanner({
        kind: "danger",
        text:
          err instanceof ApiClientError
            ? `[${err.code} HTTP ${err.status}] ${err.message}`
            : "Cancellation failed.",
      });
      setCancelOpen(false);
    } finally {
      setRunBusy(false);
    }
  };

  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;
  if (!snapshot) return null;

  const inv = snapshot.investigation;
  const isTerminal =
    inv.status === "COMPLETED" || inv.status === "FAILED" || inv.status === "CANCELLED";
  const latestChange = changes.length > 0 ? changes[changes.length - 1] : null;
  const latestPct = latestChange?.structured_result?.percent_valid_area_affected;
  const stageIdx = LIFECYCLE_STAGES.indexOf(inv.status as (typeof LIFECYCLE_STAGES)[number]);
  const persistedCancelTransition = [...snapshot.transition_history]
    .reverse()
    .find((tr) => tr.next_state === "CANCELLED");
  const persistedCancelReason =
    persistedCancelTransition?.reason || progress?.checkpoint?.cancellation_reason || null;

  const TABS: Array<{ id: TabId; label: string; icon: React.ComponentType<{ size?: number }> }> = [
    { id: "map", label: "Geospatial Map", icon: MapIcon },
    { id: "satellite", label: "Satellite Intelligence", icon: Satellite },
    { id: "evidence", label: "Evidence Ledger", icon: Database },
    { id: "agents", label: "Agent Activity", icon: Activity },
    { id: "auditor", label: "Auditor Findings", icon: ShieldAlert },
    { id: "reviews", label: "Human Review & Approvals", icon: ShieldCheck },
    { id: "report", label: "Report", icon: FileText },
    { id: "audit", label: "Audit History", icon: History },
  ];

  return (
    <div className="fade-in">
      <div className="page-header">
        <div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 6 }}>
            <Link href="/investigations" className="quick-chip" style={{ textDecoration: "none" }}>
              <ArrowLeft size={12} aria-hidden="true" />
              <span>Investigations</span>
            </Link>
            <StatusBadge status={inv.status} />
            <ProvenanceBadge status={provenance?.status || "UNAVAILABLE"} />
            <span className="badge badge-neutral">v{snapshot.version}</span>
          </div>
          <h2 style={{ margin: 0 }}>{inv.scope.title}</h2>
          <p className="page-subtitle mono" style={{ fontSize: 12 }}>
            Case {inv.investigation_id} · Created by {inv.created_by} on {inv.created_at.slice(0, 10)}
          </p>
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <Link href="/investigations" className="btn btn-sm">
            Back to List
          </Link>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={runBusy || isTerminal || inv.scope.area_of_interest.geometry_type === "Point"}
            onClick={() => void handleRunWorkflow()}
          >
            <Play size={13} aria-hidden="true" />
            <span>{runBusy ? "Running..." : "Run Investigation Workflow"}</span>
          </button>
          <button
            type="button"
            className="btn btn-sm btn-danger"
            disabled={runBusy || isTerminal}
            onClick={() => {
              setCancelValidationError(null);
              setCancelOpen(true);
            }}
          >
            <XCircle size={13} aria-hidden="true" />
            <span>Cancel Investigation</span>
          </button>
        </div>
      </div>

      {opBanner ? (
        <div role="status" className={`banner ${opBanner.kind === "success" ? "banner-success" : "banner-danger"}`}>
          {opBanner.text}
        </div>
      ) : null}

      {inv.status === "CANCELLED" ? (
        <div role="status" className="banner banner-danger">
          <strong>Investigation Cancelled</strong>
          {persistedCancelReason ? (
            <span> — Persisted Reason: {persistedCancelReason}</span>
          ) : (
            <span> — No cancellation reason recorded in transition history.</span>
          )}
          {persistedCancelTransition ? (
            <div className="mono" style={{ fontSize: 11.5, marginTop: 4 }}>
              Actor: {persistedCancelTransition.actor} · At: {persistedCancelTransition.timestamp}
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="stepper-track" aria-label="Investigation lifecycle progress">
        {LIFECYCLE_STAGES.map((stage, i) => {
          const isCurrent = inv.status === stage;
          const isDone = stageIdx > i || inv.status === "COMPLETED";
          return (
            <span
              key={stage}
              className={`stepper-node ${isCurrent ? "current" : isDone ? "done" : ""}`}
            >
              {isDone && !isCurrent ? <CheckCircle2 size={13} aria-hidden="true" /> : null}
              <span>{stage.replace(/_/g, " ")}</span>
            </span>
          );
        })}
        {inv.status === "NEEDS_MORE_EVIDENCE" ||
        inv.status === "AWAITING_APPROVAL" ||
        inv.status === "FAILED" ||
        inv.status === "CANCELLED" ? (
          <StatusBadge status={inv.status} />
        ) : null}
      </div>

      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 16, alignItems: "flex-start" }}>
          <div style={{ flex: "1 1 420px" }}>
            <p style={{ margin: "0 0 10px", whiteSpace: "pre-wrap", color: "var(--text)" }}>
              {inv.scope.description}
            </p>
            <div className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
              AOI: {inv.scope.area_of_interest.geometry_type} ({inv.scope.area_of_interest.coordinate_reference_system}) ·
              Window: {inv.scope.requested_start_date?.slice(0, 10) || "Unbounded"} →{" "}
              {inv.scope.requested_end_date?.slice(0, 10) || "Unbounded"}
            </div>
            {provenance ? (
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 6 }}>
                <strong>Backend Provenance:</strong> {provenance.reason}
              </div>
            ) : null}
          </div>

          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <div className="stat-card" style={{ padding: "10px 14px", minWidth: 120 }}>
              <div className="stat-label">Observations</div>
              <div className="stat-value" style={{ fontSize: 20 }}>{observations.length}</div>
            </div>
            <div className="stat-card" style={{ padding: "10px 14px", minWidth: 140 }}>
              <div className="stat-label">Potential Change</div>
              <div className="stat-value" style={{ fontSize: 20 }}>
                {typeof latestPct === "number" ? `${latestPct.toFixed(2)}%` : "N/A"}
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="tab-strip" role="tablist" aria-label="Investigation sections">
        {TABS.map((item) => {
          const Icon = item.icon;
          const isSelected = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={isSelected}
              className={`tab-btn ${isSelected ? "active" : ""}`}
              onClick={() => setTab(item.id)}
            >
              <Icon size={14} aria-hidden="true" />
              <span>{item.label}</span>
            </button>
          );
        })}
      </div>

      {tab === "map" ? (
        <GeoInvestigationMap
          aoi={inv.scope.area_of_interest}
          observations={observations}
          changes={changes}
        />
      ) : null}
      {tab === "satellite" ? <SatelliteIntelligenceView investigationId={id} /> : null}
      {tab === "evidence" ? <EvidenceLedgerView investigationId={id} /> : null}
      {tab === "agents" ? <AgentActivityView investigationId={id} /> : null}
      {tab === "auditor" ? <AuditorFindingsView investigationId={id} /> : null}
      {tab === "reviews" ? <HumanReviewConsole investigationId={id} onUpdated={() => void load()} /> : null}
      {tab === "report" ? <ReportViewer investigationId={id} /> : null}
      {tab === "audit" ? <AuditHistoryView investigationId={id} /> : null}

      <ConfirmActionModal
        open={cancelOpen}
        title="Confirm Investigation Cancellation"
        description={`Cancel investigation ${inv.investigation_id}? Cancelled workflows reject subsequent runs and remote workloads on the backend.`}
        confirmLabel="Cancel Investigation"
        danger
        busy={runBusy}
        onCancel={() => {
          setCancelValidationError(null);
          setCancelOpen(false);
        }}
        onConfirm={() => void handleConfirmCancel()}
      >
        <div className="field" style={{ marginBottom: 0 }}>
          <label htmlFor="cancel-reason-input">Cancellation Reason</label>
          <input
            id="cancel-reason-input"
            className="input"
            value={cancelReason}
            onChange={(e) => {
              setCancelReason(e.target.value);
              if (e.target.value.trim()) setCancelValidationError(null);
            }}
            placeholder="Enter required reason for cancelling this investigation..."
          />
          {cancelValidationError ? (
            <div role="alert" style={{ color: "var(--danger)", fontSize: 12, marginTop: 6, fontWeight: 600 }}>
              {cancelValidationError}
            </div>
          ) : null}
        </div>
      </ConfirmActionModal>
    </div>
  );
}
