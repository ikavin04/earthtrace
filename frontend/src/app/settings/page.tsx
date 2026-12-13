"use client";

import React, { useEffect, useState } from "react";
import { CloudCog, Lock, Satellite, Server } from "lucide-react";
import { ApiClientError, defaultApiClient, getDefaultApiBaseUrl } from "@/lib/api";
import type {
  HealthStatusResponse,
  SandcoveryExecutionLogResponse,
  SettingsStatusResponse,
} from "@/lib/types";
import { ErrorBanner, LoadingSkeleton } from "@/components/StateFeedback";

export default function SettingsPage() {
  const [health, setHealth] = useState<HealthStatusResponse | null>(null);
  const [settings, setSettings] = useState<SettingsStatusResponse | null>(null);
  const [sandcovery, setSandcovery] = useState<SandcoveryExecutionLogResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [h, s, sc] = await Promise.all([
        defaultApiClient.getHealth(),
        defaultApiClient.getSettings(),
        defaultApiClient.getSandcoveryExecutions(),
      ]);
      setHealth(h);
      setSettings(s);
      setSandcovery(sc);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load backend configuration."),
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  return (
    <div className="fade-in">
      <div className="page-header">
        <div>
          <h2>Settings, Runtime Capabilities &amp; Limitations</h2>
          <p className="page-subtitle">
            Non-secret operational telemetry from <code>{getDefaultApiBaseUrl()}</code>. Secrets are never exposed to browser clients.
          </p>
        </div>
      </div>

      {loading ? <LoadingSkeleton rows={6} /> : null}
      {error ? <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} /> : null}

      {!loading && !error && settings && health ? (
        <>
          <div className="grid-3" style={{ marginBottom: 18 }}>
            <div className="stat-card">
              <div className="stat-label">
                <span>Backend Storage</span>
                <Server size={15} color="#059669" aria-hidden="true" />
              </div>
              <div className="stat-value" style={{ fontSize: 21 }}>
                {health.database_ok ? `Healthy (v${health.schema_version})` : "Unavailable"}
              </div>
              <div className="stat-hint">SQLite WAL + append-only triggers</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">
                <span>Human Auth Mode</span>
                <Lock size={15} color="#b45309" aria-hidden="true" />
              </div>
              <div className="stat-value" style={{ fontSize: 21 }}>{settings.auth_mode}</div>
              <div className="stat-hint">
                {settings.oidc_jwt_implemented ? "OIDC/JWT active" : "OIDC/JWT not yet integrated"}
              </div>
            </div>
            <div className="stat-card">
              <div className="stat-label">
                <span>Sandcovery Spending</span>
                <CloudCog size={15} color="#0284c7" aria-hidden="true" />
              </div>
              <div className="stat-value" style={{ fontSize: 21 }}>{settings.sandcovery_default_policy}</div>
              <div className="stat-hint">Paid allowed: {String(settings.allow_paid_sandcovery)}</div>
            </div>
          </div>

          <div className="grid-2">
            <div className="card">
              <h3 className="card-title">
                <Lock size={16} color="var(--accent)" aria-hidden="true" />
                <span>Backend Health &amp; Security Configuration</span>
              </h3>
              <table className="data-table">
                <tbody>
                  <tr><td><strong>API Status</strong></td><td>{health.status}</td></tr>
                  <tr><td><strong>Database OK</strong></td><td>{String(health.database_ok)} (SQLite schema v{health.schema_version})</td></tr>
                  <tr><td><strong>Auth Mode</strong></td><td>{settings.auth_mode}</td></tr>
                  <tr><td><strong>Production OIDC/JWT</strong></td><td>{settings.oidc_jwt_implemented ? "Enabled" : "Not Implemented (explicit limitation)"}</td></tr>
                  <tr><td><strong>Max HTTP Payload</strong></td><td>{settings.max_request_bytes.toLocaleString()} bytes</td></tr>
                  <tr><td><strong>CORS Origins</strong></td><td className="mono">{settings.cors_origins.join(", ")}</td></tr>
                </tbody>
              </table>
            </div>

            <div className="card">
              <h3 className="card-title">
                <Satellite size={16} color="#0284c7" aria-hidden="true" />
                <span>Geospatial &amp; External Adapter Scope</span>
              </h3>
              <table className="data-table">
                <tbody>
                  <tr><td><strong>Supported Indices</strong></td><td>{settings.supported_satellite_indices.join(", ")}</td></tr>
                  <tr><td><strong>Unsupported Modalities</strong></td><td>{settings.unsupported_modalities.join(", ")} (explicitly unavailable)</td></tr>
                  <tr><td><strong>Jurisdiction Portals</strong></td><td>{settings.jurisdiction_adapter_mode}</td></tr>
                  <tr><td><strong>Official Records Portals</strong></td><td>{settings.official_records_adapter_mode}</td></tr>
                  <tr><td><strong>Sandcovery Default Policy</strong></td><td>{settings.sandcovery_default_policy} (paid allowed: {String(settings.allow_paid_sandcovery)})</td></tr>
                  <tr><td><strong>Map Provider Attribution</strong></td><td>Keyless SVG EPSG:4326 vector canvas (no paid basemap dependency)</td></tr>
                </tbody>
              </table>
            </div>
          </div>

          <div className="card">
            <h3 className="card-title">Sandcovery Verification Status &amp; Historical Runner Log</h3>
            <div className="banner banner-warning">
              <strong>Live Status:</strong> {sandcovery?.live_verification_status}
              <div style={{ marginTop: 4 }}>{sandcovery?.legacy_log_disclaimer}</div>
            </div>
            {sandcovery && sandcovery.entries.length > 0 ? (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Timestamp</th>
                      <th>Sandbox ID</th>
                      <th>Provider</th>
                      <th>Execution</th>
                      <th>Cleanup</th>
                      <th>Duration</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sandcovery.entries.map((entry, idx) => (
                      <tr key={`${entry.sandbox_id || "none"}-${idx}`}>
                        <td className="mono">{entry.timestamp}</td>
                        <td className="mono">{entry.sandbox_id || "N/A"}</td>
                        <td>{entry.provider || "N/A"}</td>
                        <td>{entry.execution_status} (exit {entry.exit_code ?? "?"})</td>
                        <td>{entry.cleanup_status}</td>
                        <td>{entry.duration_seconds ?? "?"}s</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p style={{ color: "var(--text-muted)", margin: 0 }}>No execution log entries found.</p>
            )}
          </div>
        </>
      ) : null}
    </div>
  );
}
