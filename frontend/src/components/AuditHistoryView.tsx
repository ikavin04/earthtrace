"use client";

import React, { useEffect, useMemo, useState } from "react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type { AuditEvent } from "@/lib/types";
import { EmptyState, ErrorBanner, LoadingSkeleton } from "./StateFeedback";

export function AuditHistoryView({ investigationId }: { investigationId: string }) {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [eventTypeFilter, setEventTypeFilter] = useState("");
  const [actorFilter, setActorFilter] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    try {
      const resp = await defaultApiClient.getAudit(investigationId, 500);
      setEvents(resp.events);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load audit log."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [investigationId]);

  const distinctTypes = useMemo(
    () => Array.from(new Set(events.map((e) => e.event_type))).sort(),
    [events],
  );

  const filtered = useMemo(() => {
    const a = actorFilter.trim().toLowerCase();
    return events.filter((ev) => {
      if (eventTypeFilter && ev.event_type !== eventTypeFilter) return false;
      if (a && !`${ev.actor} ${ev.actor_type}`.toLowerCase().includes(a)) return false;
      return true;
    });
  }, [events, eventTypeFilter, actorFilter]);

  if (!investigationId) {
    return (
      <EmptyState
        title="No Investigation Selected"
        description="Select an investigation to view its immutable append-only audit trail."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  return (
    <div>
      <div className="banner banner-info">
        <strong>Append-Only Audit Trail (Read-Only):</strong> Database triggers prohibit updating or deleting audit events. Sensitive keys are redacted backend-side before persistence.
      </div>

      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
          <h3 className="card-title" style={{ margin: 0 }}>Audit Events ({filtered.length} / {events.length})</h3>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <select
              aria-label="Filter event type"
              className="select"
              style={{ width: 230 }}
              value={eventTypeFilter}
              onChange={(e) => setEventTypeFilter(e.target.value)}
            >
              <option value="">All Event Types</option>
              {distinctTypes.map((et) => (
                <option key={et} value={et}>{et}</option>
              ))}
            </select>
            <input
              aria-label="Filter actor"
              className="input"
              style={{ width: 200 }}
              placeholder="Filter actor..."
              value={actorFilter}
              onChange={(e) => setActorFilter(e.target.value)}
            />
          </div>
        </div>

        {filtered.length === 0 ? (
          <EmptyState
            title="No Audit Events Found"
            description="No events match the active event type or actor filters."
          />
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Event Type</th>
                  <th>Actor</th>
                  <th>Timestamp</th>
                  <th>Linked IDs & Redacted Details</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((ev) => (
                  <tr key={ev.event_id}>
                    <td>
                      <span className="badge badge-neutral">{ev.event_type}</span>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-soft)", marginTop: 4 }}>
                        {ev.event_id.slice(0, 8)}
                      </div>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600 }}>{ev.actor}</div>
                      <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{ev.actor_type}</div>
                    </td>
                    <td className="mono" style={{ fontSize: 11 }}>{ev.timestamp}</td>
                    <td>
                      {ev.action_id ? (
                        <div className="mono" style={{ fontSize: 11 }}>Action: {ev.action_id}</div>
                      ) : null}
                      {ev.evidence_ids.length > 0 ? (
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          Evidence: {ev.evidence_ids.map((id) => id.slice(0, 8)).join(", ")}
                        </div>
                      ) : null}
                      <pre className="code-block" style={{ marginTop: 4 }}>
                        {JSON.stringify(ev.details, null, 2)}
                      </pre>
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
