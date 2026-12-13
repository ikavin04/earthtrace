"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Database, Link2, Search } from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import {
  ALL_EVIDENCE_TYPES,
  type EvidenceRecord,
  type EvidenceType,
  type EvidenceVerificationStatus,
} from "@/lib/types";
import {
  EmptyState,
  ErrorBanner,
  EvidenceTypeBadge,
  LoadingSkeleton,
  SafeExternalLink,
  VerificationBadge,
} from "./StateFeedback";

export function EvidenceLedgerView({ investigationId }: { investigationId: string }) {
  const [records, setRecords] = useState<EvidenceRecord[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [typeFilter, setTypeFilter] = useState<EvidenceType | "">("");
  const [statusFilter, setStatusFilter] = useState<EvidenceVerificationStatus | "">("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    try {
      const resp = await defaultApiClient.getEvidence(investigationId, "", 500);
      setRecords(resp.records);
      if (resp.records.length > 0 && !resp.records.some((r) => r.evidence_id === selectedId)) {
        setSelectedId(resp.records[0].evidence_id);
      }
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load Evidence Ledger."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [investigationId]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return records.filter((rec) => {
      if (typeFilter && rec.evidence_type !== typeFilter) return false;
      if (statusFilter && rec.verification_status !== statusFilter) return false;
      if (q) {
        const text = `${rec.evidence_id} ${rec.provenance.source} ${rec.observation_or_exact_text}`.toLowerCase();
        if (!text.includes(q)) return false;
      }
      return true;
    });
  }, [records, typeFilter, statusFilter, search]);

  const active = useMemo(
    () => filtered.find((r) => r.evidence_id === selectedId) || filtered[0] || null,
    [filtered, selectedId],
  );

  if (!investigationId) {
    return (
      <EmptyState
        title="No Investigation Selected"
        description="Choose an investigation above to browse immutable Evidence Ledger records, provenance, and relationship edges."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  return (
    <div className="fade-in">
      <div className="banner banner-info">
        <strong>Evidence Integrity Guarantees:</strong> Ledger records are append-only (<code>HYP</code> cannot be promoted to <code>VERIFIED</code>, <code>MISSING</code> records do not prove absence of approval, and <code>HUMAN</code> evidence requires backend authentication). Retrieved external text is rendered as untrusted plain text.
      </div>

      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            <button
              type="button"
              className={`quick-chip ${typeFilter === "" ? "active" : ""}`}
              onClick={() => setTypeFilter("")}
            >
              All ({records.length})
            </button>
            {ALL_EVIDENCE_TYPES.map((t) => (
              <button
                key={t}
                type="button"
                className={`quick-chip ${typeFilter === t ? "active" : ""}`}
                onClick={() => setTypeFilter(t)}
              >
                {t} ({records.filter((r) => r.evidence_type === t).length})
              </button>
            ))}
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <select
              aria-label="Filter verification status"
              className="select"
              style={{ width: 180 }}
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as EvidenceVerificationStatus | "")}
            >
              <option value="">All Verification States</option>
              <option value="VERIFIED">VERIFIED</option>
              <option value="UNVERIFIED">UNVERIFIED</option>
              <option value="CONTRADICTED">CONTRADICTED</option>
              <option value="MISSING">MISSING</option>
            </select>
            <div style={{ position: "relative" }}>
              <Search
                size={14}
                style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)", color: "var(--text-soft)" }}
                aria-hidden="true"
              />
              <input
                aria-label="Search evidence"
                className="input"
                style={{ width: 230, paddingLeft: 32 }}
                placeholder="Search ID, source, or text..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
          </div>
        </div>

        {filtered.length === 0 ? (
          <EmptyState
            title="No Matching Evidence Records"
            description="No persisted evidence matches the selected type, verification status, or search filter."
          />
        ) : (
          <div className="grid-2" style={{ alignItems: "start" }}>
            <div style={{ maxHeight: 580, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 12 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Type &amp; ID</th>
                    <th>Source &amp; Description</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((rec) => {
                    const isSelected = active?.evidence_id === rec.evidence_id;
                    return (
                      <tr
                        key={rec.evidence_id}
                        style={{
                          background: isSelected ? "rgba(16, 185, 129, 0.08)" : undefined,
                          cursor: "pointer",
                        }}
                        onClick={() => setSelectedId(rec.evidence_id)}
                      >
                        <td>
                          <EvidenceTypeBadge type={rec.evidence_type} />
                          <div className="mono" style={{ marginTop: 4 }}>{rec.evidence_id.slice(0, 8)}</div>
                        </td>
                        <td>
                          <div style={{ fontWeight: 600 }}>{rec.provenance.source}</div>
                          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                            {rec.observation_or_exact_text.slice(0, 140)}
                            {rec.observation_or_exact_text.length > 140 ? "..." : ""}
                          </div>
                        </td>
                        <td>
                          <VerificationBadge status={rec.verification_status} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {active ? (
              <div className="sticky-pane" style={{ border: "1px solid var(--border)", borderRadius: 12, padding: 16, background: "var(--surface-subtle)" }}>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 10 }}>
                  <Database size={15} color="var(--accent)" aria-hidden="true" />
                  <EvidenceTypeBadge type={active.evidence_type} />
                  <VerificationBadge status={active.verification_status} />
                  <span className="mono">{active.evidence_id}</span>
                </div>

                <div style={{ fontSize: 12.5, marginBottom: 12, display: "grid", gap: 4 }}>
                  <div><strong>Source:</strong> {active.provenance.source}</div>
                  <div>
                    <strong>Source URL / File:</strong>{" "}
                    {active.provenance.source_url ? (
                      <SafeExternalLink url={active.provenance.source_url} />
                    ) : (
                      <span className="mono">{active.provenance.source_file_reference || "None"}</span>
                    )}
                  </div>
                  <div><strong>Retrieved At:</strong> {active.provenance.retrieval_timestamp}</div>
                  {active.provenance.relevant_observation_date ? (
                    <div><strong>Relevant Date:</strong> {active.provenance.relevant_observation_date}</div>
                  ) : null}
                </div>

                <div style={{ marginBottom: 12 }}>
                  <strong style={{ fontSize: 12 }}>Observation / Exact Text</strong>
                  <div className="code-block" style={{ marginTop: 4, background: "#ffffff" }}>
                    {active.observation_or_exact_text}
                  </div>
                </div>

                <div style={{ marginBottom: 12 }}>
                  <strong style={{ fontSize: 12, display: "inline-flex", alignItems: "center", gap: 5 }}>
                    <Link2 size={13} aria-hidden="true" />
                    <span>Typed Relationships ({active.relationships.length}) &amp; Related IDs ({active.related_evidence_ids.length})</span>
                  </strong>
                  {active.relationships.length === 0 && active.related_evidence_ids.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--text-soft)", marginTop: 4 }}>No linked relationships.</div>
                  ) : (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
                      {active.relationships.map((rel) => (
                        <button
                          key={`${rel.relationship_type}-${rel.related_evidence_id}`}
                          type="button"
                          className={`btn btn-sm ${rel.relationship_type === "CONTRADICTS" ? "btn-danger" : ""}`}
                          onClick={() => {
                            setTypeFilter("");
                            setStatusFilter("");
                            setSearch("");
                            setSelectedId(rel.related_evidence_id);
                          }}
                        >
                          {rel.relationship_type} → {rel.related_evidence_id.slice(0, 8)}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <div style={{ marginBottom: 10 }}>
                  <strong style={{ fontSize: 12 }}>Method &amp; Parameters</strong>
                  <pre className="code-block" style={{ marginTop: 4, background: "#ffffff" }}>
                    {JSON.stringify(active.method_and_parameters, null, 2)}
                  </pre>
                </div>

                <div>
                  <strong style={{ fontSize: 12 }}>Structured Payload</strong>
                  <pre className="code-block" style={{ marginTop: 4, background: "#ffffff" }}>
                    {JSON.stringify(active.structured_result, null, 2)}
                  </pre>
                </div>
              </div>
            ) : null}
          </div>
        )}
      </div>
    </div>
  );
}
