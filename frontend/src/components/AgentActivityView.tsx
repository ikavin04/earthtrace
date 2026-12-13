"use client";

import React, { useEffect, useState } from "react";
import { Bot, CheckCircle2, CloudCog, Cpu, Globe, ShieldCheck, Sparkles, Terminal } from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type {
  AuditEvent,
  EvidenceRecord,
  InvestigationProgressResponse,
  InvestigationStateSnapshot,
  SandcoveryExecutionLogResponse,
  WellknownDiscoveryResult,
} from "@/lib/types";
import {
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
  SafeExternalLink,
  StatusBadge,
} from "./StateFeedback";

const SPECIALIST_ROLES = [
  { id: "investigation_orchestrator", label: "Agent 1 — Investigation Orchestrator", stage: 1, desc: "Validates inputs, manages transitions, coordinates LangGraph workflow" },
  { id: "satellite_intelligence", label: "Agent 2 — Satellite Intelligence", stage: 1, desc: "Discovers Sentinel-2 L2A imagery and records observation provenance" },
  { id: "change_detection", label: "Agent 3 — Change Detection", stage: 1, desc: "Executes deterministic Shapely/Rasterio NDVI computations" },
  { id: "environmental_alternative_explanation", label: "Agent 4 — Alternative Explanations", stage: 2, desc: "Evaluates seasonal cycles, farming, forestry, and natural drivers" },
  { id: "jurisdiction_intelligence", label: "Agent 5 — Jurisdiction Intelligence", stage: 2, desc: "Resolves environmental authorities without inventing legal scope" },
  { id: "environmental_records", label: "Agent 6 — Environmental Records", stage: 2, desc: "Searches official registries and guards against prompt injection" },
  { id: "public_records_preparation", label: "Agent 7 — Public Records Preparation", stage: 2, desc: "Drafts FOIA/RTI public record requests strictly requiring approval" },
  { id: "skeptical_evidence_auditor", label: "Agent 8 — Skeptical Evidence Auditor", stage: 3, desc: "Challenges unsupported claims, causal leaps, and math mismatches" },
  { id: "investigation_report_and_action_planner", label: "Agent 9 — Report & Action Planner", stage: 3, desc: "Compiles 17-section evidence-linked dossier for human sign-off" },
];

export function AgentActivityView({ investigationId }: { investigationId: string }) {
  const [snapshot, setSnapshot] = useState<InvestigationStateSnapshot | null>(null);
  const [progress, setProgress] = useState<InvestigationProgressResponse | null>(null);
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [toolRecords, setToolRecords] = useState<EvidenceRecord[]>([]);
  const [sandcoveryStatus, setSandcoveryStatus] = useState<SandcoveryExecutionLogResponse | null>(null);
  const [wellknownLive, setWellknownLive] = useState<WellknownDiscoveryResult | null>(null);
  const [selectedAgentId, setSelectedAgentId] = useState<string>("investigation_orchestrator");
  const [wkBusy, setWkBusy] = useState(false);
  const [wkError, setWkError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    try {
      const [snap, prog, auditRes, toolRes, scRes] = await Promise.all([
        defaultApiClient.getInvestigation(investigationId),
        defaultApiClient.getProgress(investigationId),
        defaultApiClient.getAudit(investigationId, 500),
        defaultApiClient.getEvidence(investigationId, "TOOL", 200),
        defaultApiClient.getSandcoveryExecutions(),
      ]);
      setSnapshot(snap);
      setProgress(prog);
      setEvents(auditRes.events);
      setToolRecords(toolRes.records);
      setSandcoveryStatus(scRes);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load workflow activity."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [investigationId]);

  const runWellknownDiscovery = async () => {
    if (!investigationId) return;
    setWkBusy(true);
    setWkError(null);
    try {
      const res = await defaultApiClient.discoverWellknown(investigationId, { verify_top_status: true });
      setWellknownLive(res);
      await load();
    } catch (err) {
      setWkError(err instanceof Error ? err.message : "Wellknown discovery failed.");
    } finally {
      setWkBusy(false);
    }
  };

  if (!investigationId) {
    return (
      <EmptyState
        title="No Investigation Selected"
        description="Select an investigation to view actual LangGraph execution checkpoints, specialist role events, Wellknown discovery, and Sandcovery provenance."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  const cpState = progress?.checkpoint?.state;
  const completedSet = new Set(cpState?.completed_nodes || []);
  const failedSet = new Set(cpState?.failed_nodes || []);
  const wellknownToolRecords = toolRecords.filter((r) =>
    r.provenance.source.toLowerCase().includes("wellknown"),
  );
  const sandcoveryToolRecords = toolRecords.filter((r) =>
    r.provenance.source.toLowerCase().includes("sandcovery"),
  );

  const getRoleStatus = (roleId: string) => {
    const roleEvents = events.filter(
      (e) =>
        e.actor === roleId ||
        (roleId === "investigation_orchestrator" && e.event_type === "STATE_TRANSITION"),
    );
    const status = failedSet.has(roleId)
      ? "FAILED"
      : completedSet.has(roleId)
        ? "COMPLETED"
        : roleEvents.length > 0
          ? "RECORDED"
          : "WAITING / NOT RUN";
    return { status, roleEvents };
  };

  const selectedRole = SPECIALIST_ROLES.find((r) => r.id === selectedAgentId) || SPECIALIST_ROLES[0];
  const selectedRoleState = getRoleStatus(selectedRole.id);

  return (
    <div className="fade-in">
      <div className="grid-4" style={{ marginBottom: 18 }}>
        <div className="stat-card">
          <div className="stat-label">Workflow Status</div>
          <div style={{ marginTop: 8 }}>
            <StatusBadge status={progress?.status || snapshot?.investigation.status || "CREATED"} />
          </div>
          <div className="stat-hint">Persisted LangGraph checkpoint</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">
            <span>Completed Nodes</span>
            <CheckCircle2 size={15} color="#059669" aria-hidden="true" />
          </div>
          <div className="stat-value" style={{ color: "var(--success)" }}>{completedSet.size} / 9</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Failed Nodes</div>
          <div className="stat-value" style={{ color: failedSet.size > 0 ? "var(--danger)" : undefined }}>
            {failedSet.size}
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Auditor Loops</div>
          <div className="stat-value">{cpState?.correction_iteration ?? 0}</div>
        </div>
      </div>

      {progress?.checkpoint?.cancelled ? (
        <div className="banner banner-danger">
          <strong>Workflow Cancelled:</strong>{" "}
          {progress.checkpoint.cancellation_reason || "Cancellation flag active in checkpoint."}
        </div>
      ) : null}

      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 14 }}>
          <div>
            <h3 className="card-title" style={{ margin: 0 }}>
              <Bot size={16} color="var(--accent)" aria-hidden="true" />
              <span>Nine Specialist Responsibilities &amp; Persisted Node Status</span>
            </h3>
            <p style={{ margin: "3px 0 0", fontSize: 12.5, color: "var(--text-muted)" }}>
              Click any agent node to inspect recorded audit events and checkpoint provenance.
            </p>
          </div>
        </div>

        <div className="pipeline-stage-grid" style={{ marginBottom: 16 }}>
          {[
            { stage: 1, title: "Stage 1 · Spatial & Satellite Intake" },
            { stage: 2, title: "Stage 2 · Context & Records Swarm" },
            { stage: 3, title: "Stage 3 · Skeptical Audit & Reporting" },
          ].map(({ stage, title }) => (
            <div key={stage} className="pipeline-stage-col">
              <div className="pipeline-stage-title">{title}</div>
              {SPECIALIST_ROLES.filter((r) => r.stage === stage).map((role) => {
                const { status, roleEvents } = getRoleStatus(role.id);
                const isSelected = selectedAgentId === role.id;
                const nodeCls =
                  status === "COMPLETED"
                    ? "completed"
                    : status === "FAILED"
                      ? "failed"
                      : status === "RECORDED"
                        ? "recorded"
                        : "";
                return (
                  <button
                    key={role.id}
                    type="button"
                    onClick={() => setSelectedAgentId(role.id)}
                    className={`agent-node ${nodeCls}`}
                    style={{
                      textAlign: "left",
                      cursor: "pointer",
                      width: "100%",
                      outline: isSelected ? "2px solid var(--accent)" : undefined,
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 4 }}>
                      <strong style={{ fontSize: 12.5, color: "var(--text)" }}>{role.label}</strong>
                      <span
                        className={`badge ${
                          status === "FAILED"
                            ? "badge-danger"
                            : status === "COMPLETED"
                              ? "badge-success"
                              : status === "RECORDED"
                                ? "badge-info"
                                : "badge-neutral"
                        }`}
                      >
                        {status}
                      </span>
                    </div>
                    <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{role.desc}</div>
                    <div style={{ fontSize: 11, color: "var(--text-soft)", marginTop: 6 }}>
                      {roleEvents.length} audit event(s)
                    </div>
                  </button>
                );
              })}
            </div>
          ))}
        </div>

        <div style={{ background: "var(--surface-subtle)", border: "1px solid var(--border)", borderRadius: 12, padding: 14 }}>
          <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Terminal size={15} color="var(--accent)" aria-hidden="true" />
              <strong>{selectedRole.label}</strong>
            </div>
            <span className="badge badge-neutral">{selectedRoleState.status}</span>
          </div>
          {selectedRoleState.roleEvents.length === 0 ? (
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--text-soft)" }}>
              No workflow events recorded yet for this specialist role.
            </p>
          ) : (
            <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12.5 }}>
              {selectedRoleState.roleEvents.slice(0, 6).map((ev) => (
                <li key={ev.event_id} style={{ marginBottom: 4 }}>
                  <strong>{ev.event_type}</strong> ({ev.timestamp})
                  {ev.evidence_ids.length > 0 ? ` — ${ev.evidence_ids.length} evidence ref(s)` : ""}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
            <h3 className="card-title" style={{ margin: 0 }}>
              <Globe size={16} color="#0284c7" aria-hidden="true" />
              <span>Wellknown Discovery Status</span>
            </h3>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={wkBusy}
              onClick={() => void runWellknownDiscovery()}
            >
              <Sparkles size={13} aria-hidden="true" />
              <span>{wkBusy ? "Querying..." : "Run Capability Discovery"}</span>
            </button>
          </div>
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", marginTop: 0 }}>
            Discovered external agents remain unverified recommendations (<code>auto_executed=False</code>) and are never automatically executed.
          </p>
          {wkError ? <ErrorBanner title="Wellknown Error" message={wkError} /> : null}
          {wellknownLive ? (
            <div style={{ marginBottom: 10 }}>
              {wellknownLive.recommendations.map((rec) => (
                <div key={rec.requirement_name} style={{ border: "1px solid var(--border)", borderRadius: 10, padding: 10, marginBottom: 8, background: "var(--surface-subtle)" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <strong>{rec.requirement_name}</strong>
                    <span className="badge badge-neutral">auto_executed: {String(rec.auto_executed)}</span>
                  </div>
                  <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 4 }}>
                    Recommended: {rec.recommended_handle || "None"} · Observed status:{" "}
                    {rec.verified_status || "unavailable"}
                  </div>
                  {rec.recommended_endpoint ? (
                    <div style={{ fontSize: 12, marginTop: 4 }}>
                      Endpoint: <SafeExternalLink url={rec.recommended_endpoint} />
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          ) : null}
          {wellknownToolRecords.length === 0 ? (
            <p style={{ fontSize: 12.5, color: "var(--text-soft)" }}>
              No Wellknown discovery records persisted for this investigation yet.
            </p>
          ) : (
            wellknownToolRecords.map((rec) => (
              <div key={rec.evidence_id} style={{ borderTop: "1px solid var(--border)", paddingTop: 8, marginTop: 8, fontSize: 12 }}>
                <div><strong>{rec.observation_or_exact_text}</strong></div>
                <div className="mono" style={{ color: "var(--text-soft)" }}>
                  ID: {rec.evidence_id} · Auto-executed: {String(rec.structured_result?.auto_executed ?? false)}
                </div>
              </div>
            ))
          )}
        </div>

        <div className="card">
          <h3 className="card-title">
            <CloudCog size={16} color="#059669" aria-hidden="true" />
            <span>Sandcovery Remote Workload &amp; Cost Guard Visibility</span>
          </h3>
          <div className="banner banner-info" style={{ marginBottom: 10 }}>
            <div><strong>Default Spending Policy:</strong> {sandcoveryStatus?.default_spending_policy || "FREE_ONLY"}</div>
            <div><strong>Paid Policies Allowed:</strong> {String(sandcoveryStatus?.allow_paid_sandcovery ?? false)}</div>
            <div style={{ marginTop: 4 }}>{sandcoveryStatus?.live_verification_status}</div>
          </div>
          {sandcoveryToolRecords.length === 0 ? (
            <p style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
              No Sandcovery remote manifest execution records persisted on this investigation. Use the Human Review Console with a backend-registered approval to run an approved FREE_ONLY verification workload.
            </p>
          ) : (
            sandcoveryToolRecords.map((rec) => {
              const sr = rec.structured_result || {};
              return (
                <div key={rec.evidence_id} style={{ borderTop: "1px solid var(--border)", paddingTop: 8, marginTop: 8, fontSize: 12 }}>
                  <div><strong>{rec.observation_or_exact_text}</strong></div>
                  <div className="mono" style={{ color: "var(--text-muted)", marginTop: 4 }}>
                    Sandbox: {String(sr.sandbox_id || "N/A")} · Comparison: {String(sr.comparison_outcome || "N/A")} · Cleanup: {String(sr.cleanup_status || "N/A")}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      <div className="card">
        <h3 className="card-title">
          <Cpu size={16} color="var(--info)" aria-hidden="true" />
          <span>Persisted State Transition History ({snapshot?.transition_history.length || 0})</span>
        </h3>
        {!snapshot?.transition_history.length ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>No state transitions recorded yet (investigation remains in CREATED).</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Transition</th>
                  <th>Actor</th>
                  <th>Timestamp</th>
                  <th>Reason &amp; Evidence Gates</th>
                </tr>
              </thead>
              <tbody>
                {snapshot.transition_history.map((tr) => (
                  <tr key={tr.transition_id}>
                    <td className="mono">v{tr.version}</td>
                    <td>
                      <StatusBadge status={tr.previous_state} /> → <StatusBadge status={tr.next_state} />
                    </td>
                    <td>{tr.actor} ({tr.actor_type})</td>
                    <td className="mono">{tr.timestamp}</td>
                    <td>
                      <div>{tr.reason}</div>
                      {tr.validation_evidence_id ? (
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)" }}>
                          Validation: {tr.validation_evidence_id}
                        </div>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
