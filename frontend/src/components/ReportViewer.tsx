"use client";

import React, { useEffect, useState } from "react";
import { Download, FileCheck2, FileText, Link2, ShieldAlert } from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type { EvidenceRecord, ReportResponse } from "@/lib/types";
import {
  EmptyState,
  ErrorBanner,
  EvidenceTypeBadge,
  LoadingSkeleton,
  ProvenanceBadge,
} from "./StateFeedback";

const REPORT_SECTION_ORDER: Array<{ key: keyof ReportResponse["report"]["sections"]; label: string }> = [
  { key: "executive_summary", label: "1. Executive Summary" },
  { key: "investigation_location", label: "2. Investigation Location" },
  { key: "investigation_scope", label: "3. Investigation Scope" },
  { key: "satellite_observations", label: "4. Satellite Observations" },
  { key: "acquisition_dates", label: "5. Acquisition Dates" },
  { key: "geospatial_methodology", label: "6. Geospatial Methodology" },
  { key: "detected_changes", label: "7. Detected Changes" },
  { key: "alternative_explanations", label: "8. Alternative Explanations" },
  { key: "official_records_reviewed", label: "9. Official Records Reviewed" },
  { key: "jurisdictional_findings", label: "10. Jurisdictional Findings" },
  { key: "missing_records", label: "11. Missing Records" },
  { key: "conflicting_evidence", label: "12. Conflicting Evidence" },
  { key: "skeptical_audit_findings", label: "13. Skeptical Audit Findings" },
  { key: "evidence_limitations", label: "14. Evidence Limitations" },
  { key: "confidence_assessment", label: "15. Confidence Assessment" },
  { key: "human_review_requirements", label: "16. Human Review Requirements" },
  { key: "recommended_next_actions", label: "17. Recommended Next Actions" },
];

export function ReportViewer({ investigationId }: { investigationId: string }) {
  const [reportData, setReportData] = useState<ReportResponse | null>(null);
  const [evidenceMap, setEvidenceMap] = useState<Record<string, EvidenceRecord>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    setReportData(null);
    try {
      const [rep, ev] = await Promise.all([
        defaultApiClient.getReport(investigationId),
        defaultApiClient.getEvidence(investigationId, "", 500),
      ]);
      setReportData(rep);
      const map: Record<string, EvidenceRecord> = {};
      for (const r of ev.records) map[r.evidence_id] = r;
      setEvidenceMap(map);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load investigation report."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [investigationId]);

  const handleSafeJsonExport = () => {
    if (!reportData) return;
    const blob = new Blob([JSON.stringify(reportData, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `earthtrace-report-${investigationId.slice(0, 8)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  if (!investigationId) {
    return (
      <EmptyState
        title="No Investigation Selected"
        description="Select an investigation to inspect the 17-section evidence-linked investigation report."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) {
    if (error.status === 404) {
      return (
        <EmptyState
          title="No Report Generated Yet"
          description="Run the LangGraph investigation workflow first to generate an evidence-linked 17-section report."
        />
      );
    }
    return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;
  }
  if (!reportData) return null;

  const rep = reportData.report;

  return (
    <div className="fade-in">
      <div className={`banner ${rep.is_finalizable ? "banner-success" : "banner-warning"}`}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 12, alignItems: "center" }}>
          <div style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
            {rep.is_finalizable ? (
              <FileCheck2 size={19} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
            ) : (
              <ShieldAlert size={19} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
            )}
            <div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 4 }}>
                <strong>Cautious Conclusion Category:</strong> {rep.cautious_conclusion}
                <ProvenanceBadge status={reportData.provenance?.status || "UNAVAILABLE"} />
              </div>
              <div style={{ fontSize: 12.5, marginTop: 4 }}>
                Finalizable: <strong>{rep.is_finalizable ? "YES" : "NO — Blocked Pending Human Review / Evidence"}</strong>
                {" · "}Generated: {rep.generated_at}
              </div>
              {reportData.provenance?.reason ? (
                <div style={{ fontSize: 12, marginTop: 4 }}>
                  <strong>Provenance Basis:</strong> {reportData.provenance.reason}
                </div>
              ) : null}
              {reportData.provenance ? (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
                  <span className={`badge ${reportData.provenance.url_safety_verified ? "badge-green" : "badge-slate"}`}>
                    URL Safety: {reportData.provenance.url_safety_verified ? "OK" : "No"}
                  </span>
                  <span className={`badge ${reportData.provenance.provider_identity_verified ? "badge-green" : "badge-slate"}`}>
                    Provider Identity: {reportData.provenance.provider_identity_verified ? "OK" : "No"}
                  </span>
                  <span className={`badge ${reportData.provenance.metadata_consistency_verified ? "badge-green" : "badge-slate"}`}>
                    STAC Consistency: {reportData.provenance.metadata_consistency_verified ? "OK" : "No"}
                  </span>
                  <span className={`badge ${reportData.provenance.asset_retrieval_verified ? "badge-green" : "badge-slate"}`}>
                    Asset Retrieval: {reportData.provenance.asset_retrieval_verified ? "OK" : "No"}
                  </span>
                  <span className={`badge ${reportData.provenance.sha256_integrity_verified ? "badge-green" : "badge-slate"}`}>
                    SHA-256 Chain: {reportData.provenance.sha256_integrity_verified ? "OK" : "No"}
                  </span>
                  <span className="badge badge-amber">
                    Digital Signature: {reportData.provenance.cryptographic_signature_verified ? "Verified" : "None (Unsigned Public COG)"}
                  </span>
                </div>
              ) : null}
            </div>
          </div>
          <button type="button" className="btn btn-sm" onClick={handleSafeJsonExport}>
            <Download size={13} aria-hidden="true" />
            <span>Export Safe JSON</span>
          </button>
        </div>
        {rep.blocking_reasons.length > 0 ? (
          <ul style={{ margin: "10px 0 0", paddingLeft: 20 }}>
            {rep.blocking_reasons.map((b, idx) => (
              <li key={idx}>{b}</li>
            ))}
          </ul>
        ) : null}
      </div>

      <div className="card">
        <h3 className="card-title">
          <Link2 size={16} color="#0284c7" aria-hidden="true" />
          <span>Evidence-Linked Material Claims ({rep.material_claims.length})</span>
        </h3>
        {rep.material_claims.length === 0 ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>
            No formal material claims attached to this report.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Claim Statement</th>
                  <th>Claim Type</th>
                  <th>Supporting Evidence IDs</th>
                </tr>
              </thead>
              <tbody>
                {rep.material_claims.map((claim) => (
                  <tr key={claim.claim_id}>
                    <td>{claim.statement}</td>
                    <td><span className="badge badge-neutral">{claim.claim_type}</span></td>
                    <td>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                        {claim.evidence_ids.map((eid) => {
                          const linked = evidenceMap[eid];
                          return (
                            <span key={eid} className="badge badge-info" title={linked?.provenance.source || eid}>
                              {linked ? linked.evidence_type : "EVIDENCE"}:{eid.slice(0, 8)}
                            </span>
                          );
                        })}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card">
        <h3 className="card-title">
          <FileText size={16} color="var(--accent)" aria-hidden="true" />
          <span>Complete 17-Section Investigation Report</span>
        </h3>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 14 }}>
          {REPORT_SECTION_ORDER.map(({ key, label }, idx) => (
            <a
              key={key}
              href={`#report-${key}`}
              className="quick-chip"
              style={{ textDecoration: "none", fontSize: 11.5 }}
            >
              §{idx + 1} · {label.replace(/^\d+\.\s*/, "")}
            </a>
          ))}
        </div>

        {REPORT_SECTION_ORDER.map(({ key, label }) => (
          <div id={`report-${key}`} key={key} style={{ borderTop: "1px solid var(--border)", paddingTop: 14, marginTop: 14 }}>
            <h4 style={{ margin: "0 0 6px", fontSize: 14.5, fontWeight: 700, color: "var(--text)" }}>{label}</h4>
            <p style={{ margin: 0, whiteSpace: "pre-wrap", color: "var(--text-muted)", lineHeight: 1.6 }}>
              {rep.sections[key]}
            </p>
          </div>
        ))}
      </div>

      <div className="card">
        <h3 className="card-title">Evidence Breakdown by Type</h3>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
          {Object.entries(rep.evidence_by_type).map(([t, ids]) => (
            <div key={t} style={{ border: "1px solid var(--border)", borderRadius: 10, padding: "8px 13px", background: "var(--surface-subtle)" }}>
              <EvidenceTypeBadge type={t} /> <strong style={{ marginLeft: 4 }}>{ids.length}</strong>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
