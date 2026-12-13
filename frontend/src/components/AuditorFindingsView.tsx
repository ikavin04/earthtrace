"use client";

import React, { useEffect, useState } from "react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type { EvidenceRecord } from "@/lib/types";
import { EmptyState, ErrorBanner, EvidenceTypeBadge, LoadingSkeleton, VerificationBadge } from "./StateFeedback";

export function AuditorFindingsView({ investigationId }: { investigationId: string }) {
  const [objections, setObjections] = useState<EvidenceRecord[]>([]);
  const [humanReviews, setHumanReviews] = useState<EvidenceRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    try {
      const [objRes, humanRes] = await Promise.all([
        defaultApiClient.getObjections(investigationId),
        defaultApiClient.getEvidence(investigationId, "HUMAN", 100),
      ]);
      setObjections(objRes.records);
      setHumanReviews(humanRes.records);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load Skeptical Auditor findings."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [investigationId]);

  if (!investigationId) {
    return (
      <EmptyState
        title="No Investigation Selected"
        description="Select an investigation to inspect Skeptical Evidence Auditor objections and unresolved evidence conflicts."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={5} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  return (
    <div>
      <div className="banner banner-info">
        <strong>Auditor Independence:</strong> Skeptical Evidence Auditor objections inspect original evidence records directly. Objections and conflicts remain read-only in the UI and cannot be unilaterally dismissed by frontend controls.
      </div>

      {objections.length === 0 ? (
        <EmptyState
          title="No Skeptical Auditor Objections Recorded"
          description="No CONFLICT or objection records were persisted for this investigation."
        />
      ) : (
        objections.map((rec) => {
          const sr = rec.structured_result || {};
          const severity = String(sr.severity || (rec.evidence_type === "CONFLICT" ? "BLOCKER" : "WARNING"));
          const resStatus = String(sr.resolution_status || "OPEN");
          const claim = String(sr.claim_being_challenged || rec.observation_or_exact_text);
          const reason = String(sr.reason || rec.observation_or_exact_text);
          const additional = String(sr.additional_evidence_required || "Not specified");
          const correction = String(sr.recommended_correction || "Refer to responsible role or human reviewer");
          const relevantIds = Array.isArray(sr.relevant_evidence_ids)
            ? (sr.relevant_evidence_ids as string[])
            : rec.related_evidence_ids;

          return (
            <div className="card" key={rec.evidence_id}>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 10 }}>
                <EvidenceTypeBadge type={rec.evidence_type} />
                <VerificationBadge status={rec.verification_status} />
                <span className={`badge ${severity === "BLOCKER" ? "badge-danger" : "badge-warning"}`}>
                  Severity: {severity}
                </span>
                <span className="badge badge-neutral">Resolution: {resStatus}</span>
                <span className="mono" style={{ color: "var(--text-soft)" }}>
                  Objection: {String(sr.objection_id || rec.evidence_id)}
                </span>
              </div>

              <div className="grid-2">
                <div>
                  <strong style={{ fontSize: 12 }}>Original Claim Challenged</strong>
                  <p style={{ margin: "4px 0 10px" }}>{claim}</p>
                  <strong style={{ fontSize: 12 }}>Objection Reason</strong>
                  <p style={{ margin: "4px 0 10px", color: "var(--text-muted)" }}>{reason}</p>
                </div>
                <div>
                  <strong style={{ fontSize: 12 }}>Missing / Additional Evidence Required</strong>
                  <p style={{ margin: "4px 0 10px", color: "var(--text-muted)" }}>{additional}</p>
                  <strong style={{ fontSize: 12 }}>Recommended Correction</strong>
                  <p style={{ margin: "4px 0 10px", color: "var(--text-muted)" }}>{correction}</p>
                </div>
              </div>

              <div style={{ fontSize: 12 }}>
                <strong>Related Evidence IDs:</strong>{" "}
                {relevantIds.length > 0 ? (
                  <span className="mono">{relevantIds.join(", ")}</span>
                ) : (
                  <span style={{ color: "var(--text-soft)" }}>None linked</span>
                )}
              </div>
            </div>
          );
        })
      )}

      <div className="card">
        <h3 className="card-title">Authenticated Human Reviewer Decisions ({humanReviews.length})</h3>
        {humanReviews.length === 0 ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>
            No authenticated human review decision recorded yet.
          </p>
        ) : (
          humanReviews.map((h) => (
            <div key={h.evidence_id} style={{ borderTop: "1px solid var(--border)", paddingTop: 8, marginTop: 8 }}>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <span className="badge badge-success">{String(h.structured_result?.decision || "HUMAN")}</span>
                <strong>{String(h.structured_result?.reviewer_identity || "Authenticated reviewer")}</strong>
                <span className="mono" style={{ fontSize: 11, color: "var(--text-soft)" }}>
                  {h.provenance.retrieval_timestamp}
                </span>
              </div>
              <p style={{ margin: "6px 0 0" }}>{h.observation_or_exact_text}</p>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
