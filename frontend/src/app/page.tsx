"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Bot,
  CheckCircle2,
  Compass,
  FolderSearch,
  Layers,
  Plus,
  Satellite,
  Scale,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import {
  ALL_INVESTIGATION_STATUSES,
  type HealthStatusResponse,
  type InvestigationListItem,
  type SandcoveryExecutionLogResponse,
  type SettingsStatusResponse,
} from "@/lib/types";
import { EmptyState, ErrorBanner, LoadingSkeleton, StatusBadge } from "@/components/StateFeedback";

export default function OverviewPage() {
  const [items, setItems] = useState<InvestigationListItem[]>([]);
  const [health, setHealth] = useState<HealthStatusResponse | null>(null);
  const [settings, setSettings] = useState<SettingsStatusResponse | null>(null);
  const [sandcovery, setSandcovery] = useState<SandcoveryExecutionLogResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [invRes, hRes, sRes, scRes] = await Promise.all([
        defaultApiClient.listInvestigations({ limit: 100 }),
        defaultApiClient.getHealth(),
        defaultApiClient.getSettings(),
        defaultApiClient.getSandcoveryExecutions(),
      ]);
      setItems(invRes.items);
      setHealth(hRes);
      setSettings(sRes);
      setSandcovery(scRes);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load platform overview."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const awaitingReview = items.filter(
    (it) =>
      it.investigation.status === "AWAITING_HUMAN_REVIEW" ||
      it.investigation.status === "AWAITING_APPROVAL",
  ).length;
  const completedCount = items.filter((it) => it.investigation.status === "COMPLETED").length;
  const needsMoreCount = items.filter((it) => it.investigation.status === "NEEDS_MORE_EVIDENCE").length;

  return (
    <div className="fade-in">
      <section className="hero-panel">
        <div className="hero-inner">
          <div>
            <div className="hero-eyebrow">
              <Sparkles size={13} aria-hidden="true" />
              <span>Multi-Agent Environmental Investigation Workspace</span>
            </div>
            <h2 className="hero-title">
              Verify land-cover change with satellite telemetry, skeptical AI audit, and human authority.
            </h2>
            <p className="hero-copy">
              EarthTrace orchestrates nine specialized agents over deterministic Sentinel-2 NDVI calculations and an append-only Evidence Ledger—ensuring vegetation shifts are never mislabeled as legal findings without verified human review.
            </p>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 10, marginTop: 18 }}>
              <Link href="/investigations/new" className="btn btn-primary">
                <Plus size={16} aria-hidden="true" />
                <span>Start New Investigation</span>
              </Link>
              <Link href="/investigations" className="btn btn-ghost-dark">
                <FolderSearch size={15} aria-hidden="true" />
                <span>Explore Investigations</span>
              </Link>
              <Link href="/agents" className="btn btn-ghost-dark">
                <Bot size={15} aria-hidden="true" />
                <span>View 9-Agent Pipeline</span>
              </Link>
            </div>
          </div>

          <div
            style={{
              background: "rgba(255, 255, 255, 0.06)",
              border: "1px solid rgba(255, 255, 255, 0.14)",
              borderRadius: 14,
              padding: "14px 16px",
              minWidth: 260,
              backdropFilter: "blur(8px)",
            }}
          >
            <div style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: "0.08em", color: "#94a3b8", fontWeight: 700, marginBottom: 10 }}>
              Live Engine Status
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 12.5 }}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                <span style={{ color: "#cbd5e1" }}>Storage Engine</span>
                <strong style={{ color: health?.database_ok ? "#6ee7b7" : "#fca5a5" }}>
                  {health ? (health.database_ok ? `SQLite v${health.schema_version}` : "Unavailable") : "Checking..."}
                </strong>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                <span style={{ color: "#cbd5e1" }}>Satellite Modalities</span>
                <strong style={{ color: "#f8fafc" }}>NDVI Optical Only</strong>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                <span style={{ color: "#cbd5e1" }}>Reviewer Gate</span>
                <strong style={{ color: settings?.reviewer_authenticator_configured ? "#6ee7b7" : "#fde68a" }}>
                  {settings?.reviewer_authenticator_configured ? "Authenticator Active" : "Fail-Closed (401)"}
                </strong>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                <span style={{ color: "#cbd5e1" }}>Sandcovery Policy</span>
                <strong style={{ color: "#f8fafc" }}>{sandcovery?.default_spending_policy || "FREE_ONLY"}</strong>
              </div>
            </div>
          </div>
        </div>
      </section>

      {loading ? <LoadingSkeleton rows={6} /> : null}
      {error ? <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} /> : null}

      {!loading && !error ? (
        <>
          <div className="grid-4" style={{ marginBottom: 18 }}>
            <div className="stat-card">
              <div className="stat-label">
                <span>Total Investigations</span>
                <Layers size={15} color="#0284c7" aria-hidden="true" />
              </div>
              <div className="stat-value">{items.length}</div>
              <div className="stat-hint">Persisted backend state snapshots</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">
                <span>Pending Human Gate</span>
                <ShieldCheck size={15} color="#b45309" aria-hidden="true" />
              </div>
              <div className="stat-value" style={{ color: awaitingReview > 0 ? "var(--warning)" : undefined }}>
                {awaitingReview}
              </div>
              <div className="stat-hint">Awaiting approval or reviewer signoff</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">
                <span>Needs More Evidence</span>
                <Compass size={15} color="#0369a1" aria-hidden="true" />
              </div>
              <div className="stat-value">{needsMoreCount}</div>
              <div className="stat-hint">Blocked by missing or conflicting proof</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">
                <span>Completed (Verified)</span>
                <CheckCircle2 size={15} color="#059669" aria-hidden="true" />
              </div>
              <div className="stat-value" style={{ color: "var(--success)" }}>{completedCount}</div>
              <div className="stat-hint">Authenticated human decision recorded</div>
            </div>
          </div>

          <div className="card">
            <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 14 }}>
              <div>
                <h3 className="card-title" style={{ margin: 0 }}>How the Nine-Agent Investigation Pipeline Works</h3>
                <p style={{ margin: "3px 0 0", fontSize: 12.5, color: "var(--text-muted)" }}>
                  Every step writes immutable evidence records linked to provenance before human sign-off.
                </p>
              </div>
              <Link href="/agents" className="btn btn-sm">
                <span>Inspect Live Agents</span>
                <ArrowRight size={13} aria-hidden="true" />
              </Link>
            </div>
            <div className="grid-3">
              <div style={{ background: "var(--surface-subtle)", border: "1px solid var(--border)", borderRadius: 12, padding: 14 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                  <span className="badge badge-info">Stage 1</span>
                  <Satellite size={15} color="#0284c7" aria-hidden="true" />
                  <strong style={{ fontSize: 13.5 }}>AOI &amp; Satellite Intake</strong>
                </div>
                <p style={{ margin: 0, fontSize: 12.5, color: "var(--text-muted)" }}>
                  Orchestrator, Satellite Intelligence &amp; Deterministic Change Detection validate polygons via Shapely and compute cloud-masked NDVI metrics.
                </p>
              </div>
              <div style={{ background: "var(--surface-subtle)", border: "1px solid var(--border)", borderRadius: 12, padding: 14 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                  <span className="badge badge-neutral">Stage 2</span>
                  <Scale size={15} color="#059669" aria-hidden="true" />
                  <strong style={{ fontSize: 13.5 }}>Context, Permits &amp; Alternatives</strong>
                </div>
                <p style={{ margin: 0, fontSize: 12.5, color: "var(--text-muted)" }}>
                  Alternative Explanations, Jurisdiction &amp; Records agents preserve seasonal or agricultural hypotheses plus Wellknown tool candidates.
                </p>
              </div>
              <div style={{ background: "var(--surface-subtle)", border: "1px solid var(--border)", borderRadius: 12, padding: 14 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                  <span className="badge badge-warning">Stage 3</span>
                  <ShieldCheck size={15} color="#b45309" aria-hidden="true" />
                  <strong style={{ fontSize: 13.5 }}>Skeptical Audit &amp; Human Gate</strong>
                </div>
                <p style={{ margin: 0, fontSize: 12.5, color: "var(--text-muted)" }}>
                  Skeptical Evidence Auditor challenges weak causal claims before Report Planner compiles a 17-section dossier for authenticated Human Review.
                </p>
              </div>
            </div>
          </div>

          <div className="grid-2">
            <div className="card">
              <h3 className="card-title">State Distribution Across All 11 Lifecycle States</h3>
              <p style={{ margin: "0 0 12px", fontSize: 12.5, color: "var(--text-muted)" }}>
                Click any lifecycle state to filter matching investigations in the dashboard.
              </p>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                {ALL_INVESTIGATION_STATUSES.map((st) => {
                  const cnt = items.filter((i) => i.investigation.status === st).length;
                  return (
                    <Link
                      key={st}
                      href={`/investigations?status=${encodeURIComponent(st)}`}
                      className="quick-chip"
                      style={{ textDecoration: "none" }}
                    >
                      <StatusBadge status={st} />
                      <strong style={{ color: "var(--text)", marginLeft: 2 }}>{cnt}</strong>
                    </Link>
                  );
                })}
              </div>
            </div>

            <div className="card">
              <h3 className="card-title">System Boundaries &amp; Transparency</h3>
              <div style={{ display: "grid", gap: 10, fontSize: 13 }}>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12, paddingBottom: 8, borderBottom: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)" }}>Backend Database</span>
                  <strong style={{ textAlign: "right" }}>
                    {health?.database_ok ? "Connected (SQLite WAL + append-only triggers)" : "Unavailable"}
                  </strong>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12, paddingBottom: 8, borderBottom: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)" }}>Human Identity Auth</span>
                  <strong style={{ textAlign: "right" }}>
                    {settings?.reviewer_authenticator_configured
                      ? "Host authenticator active (OIDC/JWT not integrated)"
                      : "Unconfigured — human endpoints fail closed (401)"}
                  </strong>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12, paddingBottom: 8, borderBottom: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)" }}>Satellite Indices</span>
                  <strong style={{ textAlign: "right" }}>NDVI supported · NBR &amp; Sentinel-1 SAR unavailable</strong>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12, paddingBottom: 8, borderBottom: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)" }}>Jurisdiction &amp; Permits</span>
                  <strong style={{ textAlign: "right" }}>Adapter interfaces only (missing online ≠ no approval)</strong>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                  <span style={{ color: "var(--text-muted)" }}>Sandcovery Isolation</span>
                  <strong style={{ textAlign: "right" }}>
                    {sandcovery?.default_spending_policy} · {sandcovery?.live_verification_status}
                  </strong>
                </div>
              </div>
            </div>
          </div>

          <div className="card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
              <div>
                <h3 className="card-title" style={{ margin: 0 }}>Recent Investigations</h3>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  Persisted records ordered by latest backend activity
                </span>
              </div>
              <Link href="/investigations" className="btn btn-sm">
                <span>View All</span>
                <ArrowRight size={13} aria-hidden="true" />
              </Link>
            </div>
            {items.length === 0 ? (
              <EmptyState
                title="No Persisted Investigations"
                description="Create an investigation and validate a Polygon or BoundingBox AOI to launch EarthTrace's deterministic satellite and 9-agent workflow."
                action={
                  <Link href="/investigations/new" className="btn btn-primary btn-sm">
                    Create First Investigation
                  </Link>
                }
              />
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Investigation</th>
                      <th>Status</th>
                      <th>Evidence &amp; Conflicts</th>
                      <th>Potential Change</th>
                      <th>Review Status</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.slice(0, 8).map((item) => (
                      <tr key={item.investigation.investigation_id}>
                        <td>
                          <Link href={`/investigations/${item.investigation.investigation_id}`} style={{ fontWeight: 700, fontSize: 13.5 }}>
                            {item.investigation.scope.title}
                          </Link>
                          <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)", marginTop: 2 }}>
                            {item.investigation.investigation_id.slice(0, 8)} · Created {item.investigation.created_at.slice(0, 10)}
                          </div>
                        </td>
                        <td><StatusBadge status={item.investigation.status} /></td>
                        <td>
                          <strong>{item.evidence_count}</strong> records ·{" "}
                          <span style={{ color: item.conflict_count > 0 ? "var(--danger)" : "var(--text-muted)" }}>
                            {item.conflict_count} conflict(s)
                          </span>
                        </td>
                        <td>
                          {typeof item.potential_change_percent === "number" ? (
                            <div style={{ minWidth: 135 }}>
                              <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12, marginBottom: 4 }}>
                                <strong>{item.potential_change_percent.toFixed(2)}%</strong>
                                <span style={{ color: "var(--text-soft)" }}>
                                  {item.provenance?.status || item.data_designation || "UNKNOWN"}
                                </span>
                              </div>
                              <div className="meter-track">
                                <div
                                  className="meter-fill"
                                  style={{ width: `${Math.min(100, Math.max(4, item.potential_change_percent))}%` }}
                                />
                              </div>
                            </div>
                          ) : (
                            <span style={{ color: "var(--text-soft)" }}>Unavailable</span>
                          )}
                        </td>
                        <td><span className="badge badge-neutral">{item.review_status}</span></td>
                        <td style={{ textAlign: "right" }}>
                          <Link href={`/investigations/${item.investigation.investigation_id}`} className="btn btn-sm">
                            Open
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      ) : null}
    </div>
  );
}
