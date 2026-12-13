"use client";

import React, { useEffect, useState } from "react";
import { defaultApiClient, ApiClientError } from "@/lib/api";
import type { InvestigationListItem } from "@/lib/types";
import { LoadingSkeleton, ErrorBanner, StatusBadge } from "./StateFeedback";

export function InvestigationSelector({
  selectedId,
  onSelect,
}: {
  selectedId: string;
  onSelect: (id: string) => void;
}) {
  const [items, setItems] = useState<InvestigationListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await defaultApiClient.listInvestigations({ limit: 100 });
      setItems(resp.items);
      if (!selectedId && resp.items.length > 0) {
        onSelect(resp.items[0].investigation.investigation_id);
      }
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load investigations."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (loading) return <LoadingSkeleton rows={2} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  const active = items.find((it) => it.investigation.investigation_id === selectedId);

  return (
    <div className="card" style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center", justifyContent: "space-between" }}>
      <div style={{ flex: "1 1 340px" }}>
        <label htmlFor="investigation-selector" style={{ fontSize: 12, fontWeight: 600, display: "block", marginBottom: 4 }}>
          Active Investigation
        </label>
        <select
          id="investigation-selector"
          className="select"
          value={selectedId}
          onChange={(e) => onSelect(e.target.value)}
        >
          {items.length === 0 ? (
            <option value="">No investigations persisted yet</option>
          ) : null}
          {items.map((it) => (
            <option key={it.investigation.investigation_id} value={it.investigation.investigation_id}>
              {it.investigation.scope.title} ({it.investigation.status}) — {it.investigation.investigation_id.slice(0, 8)}
            </option>
          ))}
        </select>
      </div>
      {active ? (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
          <StatusBadge status={active.investigation.status} />
          <span className="badge badge-neutral">Evidence: {active.evidence_count}</span>
          {active.data_designation ? (
            <span className={`badge ${active.data_designation === "REAL" ? "badge-info" : "badge-warning"}`}>
              {active.data_designation}
            </span>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
