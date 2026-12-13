"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, LayoutGrid, List, Plus, RefreshCw, Search } from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import {
  ALL_INVESTIGATION_STATUSES,
  type InvestigationListItem,
  type InvestigationStatus,
} from "@/lib/types";
import { EmptyState, ErrorBanner, LoadingSkeleton, StatusBadge } from "@/components/StateFeedback";

const QUICK_FILTERS: Array<{ label: string; value: InvestigationStatus | "" }> = [
  { label: "All States", value: "" },
  { label: "Awaiting Human Review", value: "AWAITING_HUMAN_REVIEW" },
  { label: "Needs More Evidence", value: "NEEDS_MORE_EVIDENCE" },
  { label: "Executing", value: "EXECUTING" },
  { label: "Completed", value: "COMPLETED" },
  { label: "Created", value: "CREATED" },
];

export default function InvestigationsPage() {
  const [items, setItems] = useState<InvestigationListItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<InvestigationStatus | "">("");
  const [search, setSearch] = useState("");
  const [viewMode, setViewMode] = useState<"cards" | "table">("cards");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiClientError | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const qs = new URLSearchParams(window.location.search).get("status");
      if (qs && (ALL_INVESTIGATION_STATUSES as readonly string[]).includes(qs)) {
        setStatusFilter(qs as InvestigationStatus);
      }
    }
  }, []);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await defaultApiClient.listInvestigations({
        status: statusFilter,
        search: search.trim() || undefined,
        limit: 200,
      });
      setItems(resp.items);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to fetch investigations."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusFilter]);

  return (
    <div className="fade-in">
      <div className="page-header">
        <div>
          <h2>Investigations Dashboard</h2>
          <p className="page-subtitle">
            Browse active and historical cases directly from persisted backend storage. Lifecycle states are never inferred client-side.
          </p>
        </div>
        <Link href="/investigations/new" className="btn btn-primary">
          <Plus size={16} aria-hidden="true" />
          <span>New Investigation</span>
        </Link>
      </div>

      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
          {QUICK_FILTERS.map((chip) => (
            <button
              key={chip.label}
              type="button"
              className={`quick-chip ${statusFilter === chip.value ? "active" : ""}`}
              onClick={() => setStatusFilter(chip.value)}
            >
              {chip.label}
            </button>
          ))}
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
          <select
            aria-label="Filter investigation status"
            className="select"
            style={{ width: 240 }}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as InvestigationStatus | "")}
          >
            <option value="">All 11 Lifecycle States</option>
            {ALL_INVESTIGATION_STATUSES.map((st) => (
              <option key={st} value={st}>{st}</option>
            ))}
          </select>

          <div style={{ position: "relative", flex: "1 1 260px" }}>
            <Search
              size={15}
              style={{ position: "absolute", left: 11, top: "50%", transform: "translateY(-50%)", color: "var(--text-soft)" }}
              aria-hidden="true"
            />
            <input
              aria-label="Search investigations"
              className="input"
              style={{ paddingLeft: 34 }}
              placeholder="Search by title, description, creator, or ID..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>

          <button type="button" className="btn" onClick={() => void load()}>
            <RefreshCw size={14} aria-hidden="true" />
            <span>Search / Refresh</span>
          </button>

          <div style={{ display: "inline-flex", gap: 4, background: "var(--surface-muted)", padding: 4, borderRadius: 9 }}>
            <button
              type="button"
              className={`btn btn-sm ${viewMode === "cards" ? "btn-primary" : ""}`}
              style={{ border: 0, boxShadow: viewMode === "cards" ? undefined : "none" }}
              onClick={() => setViewMode("cards")}
              aria-label="Card view"
            >
              <LayoutGrid size={14} />
            </button>
            <button
              type="button"
              className={`btn btn-sm ${viewMode === "table" ? "btn-primary" : ""}`}
              style={{ border: 0, boxShadow: viewMode === "table" ? undefined : "none" }}
              onClick={() => setViewMode("table")}
              aria-label="Table view"
            >
              <List size={14} />
            </button>
          </div>
        </div>
      </div>

      {loading ? <LoadingSkeleton rows={6} /> : null}
      {error ? <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} /> : null}

      {!loading && !error && items.length === 0 ? (
        <EmptyState
          title="No Matching Investigations"
          description="No persisted investigations matched your filter criteria."
          action={
            <Link href="/investigations/new" className="btn btn-primary btn-sm">
              Start New Investigation
            </Link>
          }
        />
      ) : null}

      {!loading && !error && items.length > 0 && viewMode === "cards" ? (
        <div className="grid-2">
          {items.map((item) => {
            const inv = item.investigation;
            const aoi = inv.scope.area_of_interest;
            return (
              <div className="card card-interactive" key={inv.investigation_id} style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", marginBottom: 0 }}>
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10, marginBottom: 8 }}>
                    <div>
                      <Link href={`/investigations/${inv.investigation_id}`} style={{ fontSize: 16, fontWeight: 750, color: "var(--text)" }}>
                        {inv.scope.title}
                      </Link>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)", marginTop: 2 }}>
                        By {inv.created_by} · v{item.version} · {inv.investigation_id.slice(0, 8)}
                      </div>
                    </div>
                    <StatusBadge status={inv.status} />
                  </div>

                  <p style={{ margin: "0 0 12px", fontSize: 13, color: "var(--text-muted)", lineHeight: 1.5 }}>
                    {inv.scope.description.slice(0, 140)}
                    {inv.scope.description.length > 140 ? "..." : ""}
                  </p>

                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 12 }}>
                    <span className="badge badge-neutral">
                      {aoi.geometry_type} ({aoi.coordinate_reference_system})
                    </span>
                    <span className="badge badge-info">
                      {item.evidence_count} evidence ({item.observation_count} OBS · {item.change_count} CALC)
                    </span>
                    {item.conflict_count > 0 ? (
                      <span className="badge badge-danger">{item.conflict_count} CONFLICT</span>
                    ) : null}
                    <span className="badge badge-neutral">Review: {item.review_status}</span>
                  </div>
                </div>

                <div style={{ borderTop: "1px solid var(--border)", paddingTop: 12, display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                  <div style={{ minWidth: 165 }}>
                    {typeof item.potential_change_percent === "number" ? (
                      <>
                        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12, marginBottom: 4 }}>
                          <span>Potential Change: <strong>{item.potential_change_percent.toFixed(2)}%</strong></span>
                          <span style={{ color: "var(--text-soft)", marginLeft: 8 }}>
                            {item.provenance?.status || item.data_designation || "UNKNOWN"}
                          </span>
                        </div>
                        <div className="meter-track">
                          <div
                            className="meter-fill"
                            style={{ width: `${Math.min(100, Math.max(4, item.potential_change_percent))}%` }}
                          />
                        </div>
                      </>
                    ) : (
                      <span style={{ fontSize: 12, color: "var(--text-soft)" }}>
                        NDVI change unavailable · Updated {item.latest_activity_at.slice(0, 10)}
                      </span>
                    )}
                  </div>

                  <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                    {item.has_report ? (
                      <Link href={`/reports?investigationId=${inv.investigation_id}`} className="btn btn-sm">
                        View Report
                      </Link>
                    ) : null}
                    <Link href={`/investigations/${inv.investigation_id}`} className="btn btn-sm btn-primary">
                      <span>Open Workspace</span>
                      <ArrowRight size={13} aria-hidden="true" />
                    </Link>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      {!loading && !error && items.length > 0 && viewMode === "table" ? (
        <div className="card">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Title &amp; Operator</th>
                  <th>Status</th>
                  <th>AOI Geometry</th>
                  <th>Created &amp; Latest Activity</th>
                  <th>Evidence</th>
                  <th>Potential Change</th>
                  <th>Review / Report</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const inv = item.investigation;
                  const aoi = inv.scope.area_of_interest;
                  return (
                    <tr key={inv.investigation_id}>
                      <td>
                        <Link href={`/investigations/${inv.investigation_id}`} style={{ fontWeight: 700 }}>
                          {inv.scope.title}
                        </Link>
                        <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
                          {inv.scope.description.slice(0, 110)}
                          {inv.scope.description.length > 110 ? "..." : ""}
                        </div>
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)" }}>
                          By {inv.created_by} · v{item.version} · {inv.investigation_id.slice(0, 8)}
                        </div>
                      </td>
                      <td><StatusBadge status={inv.status} /></td>
                      <td>
                        <div>{aoi.geometry_type}</div>
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)" }}>
                          {aoi.coordinate_reference_system}
                        </div>
                      </td>
                      <td className="mono" style={{ fontSize: 11 }}>
                        <div>Created: {inv.created_at.slice(0, 19)}Z</div>
                        <div>Latest: {item.latest_activity_at.slice(0, 19)}Z</div>
                      </td>
                      <td>
                        <div>{item.evidence_count} total</div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          {item.observation_count} OBS · {item.change_count} CALC · {item.conflict_count} CONFLICT
                        </div>
                      </td>
                      <td>
                        {typeof item.potential_change_percent === "number" ? (
                          <div>
                            <strong>{item.potential_change_percent.toFixed(2)}%</strong>
                            <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                              {item.provenance?.status || item.data_designation || "UNKNOWN"}
                            </div>
                          </div>
                        ) : (
                          <span style={{ color: "var(--text-soft)" }}>Unavailable</span>
                        )}
                      </td>
                      <td>
                        <span className="badge badge-neutral">{item.review_status}</span>
                        <div style={{ marginTop: 4, fontSize: 11 }}>
                          {item.has_report ? (
                            <Link href={`/reports?investigationId=${inv.investigation_id}`}>View Report</Link>
                          ) : (
                            <span style={{ color: "var(--text-soft)" }}>No report</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </div>
  );
}
