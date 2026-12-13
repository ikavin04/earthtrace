"use client";

import React, { useEffect, useState } from "react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type {
  ApprovalDecision,
  ApprovalListResponse,
  CanonicalAction,
  EvidenceRecord,
  HumanReviewOutcome,
  InvestigationStateSnapshot,
} from "@/lib/types";
import {
  ConfirmActionModal,
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
  StatusBadge,
} from "./StateFeedback";

export function HumanReviewConsole({
  investigationId,
  onUpdated,
}: {
  investigationId: string;
  onUpdated?: () => void;
}) {
  const [snapshot, setSnapshot] = useState<InvestigationStateSnapshot | null>(null);
  const [approvals, setApprovals] = useState<ApprovalListResponse | null>(null);
  const [evidence, setEvidence] = useState<EvidenceRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const [reviewerIdentity, setReviewerIdentity] = useState("");
  const [expiryHours, setExpiryHours] = useState("24");
  const [selectedAction, setSelectedAction] = useState<CanonicalAction | null>(null);
  const [pendingDecision, setPendingDecision] = useState<ApprovalDecision>("APPROVED");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [actionBanner, setActionBanner] = useState<{ kind: "success" | "danger"; text: string } | null>(null);

  // Human Review state
  const [reviewDecision, setReviewDecision] = useState<HumanReviewOutcome>("APPROVED");
  const [reviewComments, setReviewComments] = useState("");
  const [selectedEvidenceIds, setSelectedEvidenceIds] = useState<string[]>([]);
  const [completeInvestigation, setCompleteInvestigation] = useState(false);
  const [reviewConfirmOpen, setReviewConfirmOpen] = useState(false);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    try {
      const [snap, appRes, evRes] = await Promise.all([
        defaultApiClient.getInvestigation(investigationId),
        defaultApiClient.getApprovals(investigationId),
        defaultApiClient.getEvidence(investigationId, "", 200),
      ]);
      setSnapshot(snap);
      setApprovals(appRes);
      setEvidence(evRes.records);
      if (selectedEvidenceIds.length === 0 && evRes.records.length > 0) {
        const preferred = evRes.records.find((r) => r.evidence_type === "CALC" || r.evidence_type === "OBS");
        if (preferred) setSelectedEvidenceIds([preferred.evidence_id]);
      }
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load Human Review data."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [investigationId]);

  const executeApprovalSubmit = async () => {
    if (!selectedAction || !investigationId) return;
    setSubmitting(true);
    setActionBanner(null);
    try {
      const hours = Math.max(1, Number(expiryHours) || 24);
      const expiresAt = new Date(Date.now() + hours * 3600 * 1000).toISOString();
      const contract = await defaultApiClient.submitApproval(investigationId, {
        action_type: selectedAction.action_type,
        canonical_parameters: selectedAction.canonical_parameters,
        action_id: selectedAction.action_id,
        decision: pendingDecision,
        reviewer_identity: reviewerIdentity.trim(),
        expires_at: expiresAt,
      });
      setActionBanner({
        kind: "success",
        text: `Backend recorded ${contract.decision} (approval_id=${contract.approval_id}, hash=${contract.action_hash.slice(0, 12)}...).`,
      });
      setConfirmOpen(false);
      setSelectedAction(null);
      await load();
      onUpdated?.();
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.code} HTTP ${err.status}] ${err.message}`
          : "Approval submission failed.";
      setActionBanner({ kind: "danger", text: msg });
      setConfirmOpen(false);
    } finally {
      setSubmitting(false);
    }
  };

  const executeHumanReviewSubmit = async () => {
    if (!investigationId) return;
    setSubmitting(true);
    setActionBanner(null);
    try {
      const res = await defaultApiClient.submitHumanReview(investigationId, {
        reviewer_identity: reviewerIdentity.trim(),
        decision: reviewDecision,
        related_evidence_ids: selectedEvidenceIds,
        comments: reviewComments.trim() || undefined,
        complete_investigation: completeInvestigation,
      });
      setActionBanner({
        kind: "success",
        text: `Authenticated HUMAN evidence ${res.human_review_evidence.evidence_id} recorded. Investigation status is now ${res.investigation_status}.`,
      });
      setReviewConfirmOpen(false);
      await load();
      onUpdated?.();
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.code} HTTP ${err.status}] ${err.message}`
          : "Human review submission failed.";
      setActionBanner({ kind: "danger", text: msg });
      setReviewConfirmOpen(false);
    } finally {
      setSubmitting(false);
    }
  };

  if (!investigationId) {
    return (
      <EmptyState
        title="No Investigation Selected"
        description="Select an investigation to review pending actions, submit authenticated approvals, or record human review decisions."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  return (
    <div>
      <div className="banner banner-warning">
        <strong>Backend Security Boundary:</strong> Approval and Human Review decisions fail closed (<code>HTTP 401</code>) unless the backend host has an authenticated <code>reviewer_authenticator</code> configured that accepts your reviewer identity. Every approval is cryptographically bound to Investigation ID, Action ID, Action Type, Expiry, and Canonical Parameters SHA-256.
      </div>

      {actionBanner ? (
        <div role="status" className={`banner ${actionBanner.kind === "success" ? "banner-success" : "banner-danger"}`}>
          {actionBanner.text}
        </div>
      ) : null}

      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 12 }}>
          <div>
            <h3 className="card-title" style={{ margin: 0 }}>Reviewer Credentials (Backend-Verified)</h3>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              Current status: <StatusBadge status={snapshot?.investigation.status || "CREATED"} />
            </span>
          </div>
        </div>
        <div className="grid-2">
          <div className="field">
            <label htmlFor="reviewer-identity-input">Reviewer Identity</label>
            <input
              id="reviewer-identity-input"
              className="input"
              placeholder="e.g., verified-reviewer"
              value={reviewerIdentity}
              onChange={(e) => setReviewerIdentity(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="approval-expiry-hours">Approval Validity Window (hours)</label>
            <input
              id="approval-expiry-hours"
              type="number"
              min={1}
              max={168}
              className="input"
              value={expiryHours}
              onChange={(e) => setExpiryHours(e.target.value)}
            />
          </div>
        </div>
      </div>

      <div className="card">
        <h3 className="card-title">
          Pending Proposed Actions ({approvals?.pending_actions.length || 0})
        </h3>
        {!approvals?.pending_actions.length ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>
            No pending undecided action proposals for this investigation.
          </p>
        ) : (
          approvals.pending_actions.map((act) => (
            <div
              key={act.action_id}
              style={{ border: "1px solid var(--border)", borderRadius: 6, padding: 12, marginBottom: 12 }}
            >
              <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 8, marginBottom: 8 }}>
                <div>
                  <strong>{act.action_type}</strong>
                  <div className="mono" style={{ color: "var(--text-soft)" }}>
                    Investigation: {act.investigation_id} · Action: {act.action_id}
                  </div>
                  <div className="mono" style={{ color: "var(--text-soft)" }}>
                    Canonical Hash: {act.action_hash}
                  </div>
                </div>
                <div style={{ display: "flex", gap: 8, alignItems: "flex-start" }}>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={!reviewerIdentity.trim()}
                    onClick={() => {
                      setSelectedAction(act);
                      setPendingDecision("APPROVED");
                      setConfirmOpen(true);
                    }}
                  >
                    Approve Action
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    disabled={!reviewerIdentity.trim()}
                    onClick={() => {
                      setSelectedAction(act);
                      setPendingDecision("REJECTED");
                      setConfirmOpen(true);
                    }}
                  >
                    Reject Action
                  </button>
                </div>
              </div>
              <pre className="code-block">{JSON.stringify(act.canonical_parameters, null, 2)}</pre>
            </div>
          ))
        )}
      </div>

      <div className="card">
        <h3 className="card-title">Recorded Approvals & Execution Bindings ({approvals?.count || 0})</h3>
        {!approvals?.records.length ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>No approval decisions recorded yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Decision & Reviewer</th>
                  <th>Action & Hash</th>
                  <th>Execution Status</th>
                  <th>Timestamp / Expiry</th>
                </tr>
              </thead>
              <tbody>
                {approvals.records.map((rec) => (
                  <tr key={rec.approval.approval_id}>
                    <td>
                      <span
                        className={`badge ${
                          rec.approval.decision === "APPROVED" ? "badge-success" : "badge-danger"
                        }`}
                      >
                        {rec.approval.decision}
                      </span>
                      <div style={{ fontSize: 12, marginTop: 4 }}>{rec.approval.reviewer_identity}</div>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600 }}>{rec.action_type}</div>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)" }}>
                        Action: {rec.approval.action_id.slice(0, 8)} · Hash: {rec.approval.action_hash.slice(0, 12)}...
                      </div>
                    </td>
                    <td>
                      <span className="badge badge-neutral">{rec.execution_status}</span>
                      {rec.execution_error_code ? (
                        <div className="mono" style={{ color: "var(--danger)", marginTop: 4 }}>
                          {rec.execution_error_code}
                        </div>
                      ) : null}
                    </td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      <div>At: {rec.approval.timestamp}</div>
                      <div>Exp: {rec.approval.expires_at}</div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card">
        <h3 className="card-title">Submit Authenticated Human Review Decision</h3>
        <div className="grid-2">
          <div>
            <div className="field">
              <label htmlFor="human-review-decision">Review Outcome</label>
              <select
                id="human-review-decision"
                className="select"
                value={reviewDecision}
                onChange={(e) => setReviewDecision(e.target.value as HumanReviewOutcome)}
              >
                <option value="APPROVED">APPROVED</option>
                <option value="NEEDS_MORE_EVIDENCE">NEEDS_MORE_EVIDENCE</option>
                <option value="REJECTED">REJECTED</option>
              </select>
            </div>

            <div className="field">
              <label htmlFor="human-review-comments">Reviewer Findings / Comments</label>
              <textarea
                id="human-review-comments"
                className="textarea"
                placeholder="Document human verification of satellite observations, missing records, or field follow-up..."
                value={reviewComments}
                onChange={(e) => setReviewComments(e.target.value)}
              />
            </div>

            <label style={{ display: "inline-flex", alignItems: "center", gap: 6, marginBottom: 12, fontWeight: 600 }}>
              <input
                type="checkbox"
                checked={completeInvestigation}
                onChange={(e) => setCompleteInvestigation(e.target.checked)}
              />
              Attempt gated transition to COMPLETED (enforced by backend validator)
            </label>

            <div>
              <button
                type="button"
                className="btn btn-primary"
                disabled={!reviewerIdentity.trim() || submitting}
                onClick={() => setReviewConfirmOpen(true)}
              >
                Record Human Review
              </button>
            </div>
          </div>

          <div>
            <strong style={{ fontSize: 12 }}>Link Supporting Evidence Records ({selectedEvidenceIds.length} selected)</strong>
            <div style={{ maxHeight: 230, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 6, padding: 8, marginTop: 6 }}>
              {evidence.length === 0 ? (
                <div style={{ color: "var(--text-soft)", fontSize: 12 }}>No evidence records available.</div>
              ) : (
                evidence.map((ev) => (
                  <label
                    key={ev.evidence_id}
                    style={{ display: "flex", gap: 8, alignItems: "flex-start", marginBottom: 6, fontSize: 12 }}
                  >
                    <input
                      type="checkbox"
                      checked={selectedEvidenceIds.includes(ev.evidence_id)}
                      onChange={(e) => {
                        setSelectedEvidenceIds((prev) =>
                          e.target.checked
                            ? [...prev, ev.evidence_id]
                            : prev.filter((id) => id !== ev.evidence_id),
                        );
                      }}
                    />
                    <span>
                      <strong>{ev.evidence_type}</strong>{" "}
                      <span className="mono">{ev.evidence_id.slice(0, 8)}</span> —{" "}
                      {ev.observation_or_exact_text.slice(0, 90)}
                    </span>
                  </label>
                ))
              )}
            </div>
          </div>
        </div>
      </div>

      <ConfirmActionModal
        open={confirmOpen}
        title={`Confirm Action ${pendingDecision}`}
        description={`Confirm recording ${pendingDecision} as reviewer "${reviewerIdentity}" for action ${selectedAction?.action_type || ""} (${selectedAction?.action_id || ""}) bound to hash ${selectedAction?.action_hash.slice(0, 16) || ""}...? Rejected actions cannot be dispatched.`}
        confirmLabel={`Submit ${pendingDecision}`}
        danger={pendingDecision === "REJECTED"}
        busy={submitting}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => void executeApprovalSubmit()}
      />

      <ConfirmActionModal
        open={reviewConfirmOpen}
        title="Confirm Authenticated Human Review"
        description={`Record HUMAN evidence decision "${reviewDecision}" as "${reviewerIdentity}"${completeInvestigation ? " and request gated COMPLETED state transition" : ""}? Backend authentication will fail closed if unauthorized.`}
        confirmLabel="Submit Human Review"
        danger={reviewDecision === "REJECTED"}
        busy={submitting}
        onCancel={() => setReviewConfirmOpen(false)}
        onConfirm={() => void executeHumanReviewSubmit()}
      />
    </div>
  );
}
