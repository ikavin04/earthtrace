"use client";

import React, { useEffect, useState } from "react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type {
  AuthoritativeProvenanceSummary,
  EvidenceRecord,
  InvestigationStateSnapshot,
} from "@/lib/types";
import { GeoInvestigationMap } from "./GeoInvestigationMap";
import {
  EmptyState,
  ErrorBanner,
  LoadingSkeleton,
  ProvenanceBadge,
  SafeExternalLink,
  VerificationBadge,
} from "./StateFeedback";

export function SatelliteIntelligenceView({ investigationId }: { investigationId: string }) {
  const [snapshot, setSnapshot] = useState<InvestigationStateSnapshot | null>(null);
  const [observations, setObservations] = useState<EvidenceRecord[]>([]);
  const [changes, setChanges] = useState<EvidenceRecord[]>([]);
  const [provenance, setProvenance] = useState<AuthoritativeProvenanceSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiClientError | null>(null);

  const load = async () => {
    if (!investigationId) return;
    setLoading(true);
    setError(null);
    try {
      const [snap, obsRes, chgRes] = await Promise.all([
        defaultApiClient.getInvestigation(investigationId),
        defaultApiClient.getObservations(investigationId),
        defaultApiClient.getChanges(investigationId),
      ]);
      setSnapshot(snap);
      setObservations(obsRes.records);
      setChanges(chgRes.records);
      setProvenance(chgRes.provenance || obsRes.provenance || null);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err
          : new ApiClientError(0, "UNKNOWN", "Failed to load satellite intelligence."),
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
        description="Select or create an investigation to inspect satellite observations, NDVI metrics, and geospatial provenance."
      />
    );
  }
  if (loading) return <LoadingSkeleton rows={6} />;
  if (error) return <ErrorBanner message={error.message} code={error.code} onRetry={() => void load()} />;

  return (
    <div>
      <div className="banner banner-warning">
        <strong>Scientific Interpretation Guardrail:</strong>{" "}
        NDVI differences indicate <em>potential spectral vegetation change</em> only — never confirmed deforestation. Scene cloud percentages reflect catalogue metadata and do not prove AOI valid-pixel coverage.
      </div>

      <div className="banner banner-info">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 4 }}>
          <strong>Authoritative Satellite Provenance:</strong>
          <ProvenanceBadge status={provenance?.status || "UNAVAILABLE"} />
        </div>
        <div style={{ marginTop: 4 }}>
          {provenance?.reason ||
            "Supported: Sentinel-2 optical NDVI difference threshold (NDVI_DIFFERENCE_THRESHOLD). Unavailable / Not Implemented: NBR, Sentinel-1 SAR, and multi-year persistence metrics."}
        </div>
        {provenance ? (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8, fontSize: 11.5 }}>
            <span className={`badge ${provenance.url_safety_verified ? "badge-success" : "badge-neutral"}`}>
              URL Safety: {provenance.url_safety_verified ? "Verified" : "Unverified"}
            </span>
            <span className={`badge ${provenance.provider_identity_verified ? "badge-success" : "badge-neutral"}`}>
              Provider Identity: {provenance.provider_identity_verified ? "Verified" : "Unverified"}
            </span>
            <span className={`badge ${provenance.metadata_consistency_verified ? "badge-success" : "badge-neutral"}`}>
              STAC Consistency: {provenance.metadata_consistency_verified ? "Verified" : "Unverified"}
            </span>
            <span className={`badge ${provenance.asset_retrieval_verified ? "badge-success" : "badge-neutral"}`}>
              Asset Retrieval: {provenance.asset_retrieval_verified ? "Recorded" : "Not Recorded"}
            </span>
            <span className={`badge ${provenance.sha256_integrity_verified ? "badge-success" : "badge-neutral"}`}>
              SHA-256 Chain: {provenance.sha256_integrity_verified ? "Verified" : "Unverified"}
            </span>
            <span className="badge badge-neutral">
              Digital Signature: {provenance.cryptographic_signature_verified ? "Yes" : "None (Unsigned Public COG)"}
            </span>
          </div>
        ) : null}
        <div style={{ marginTop: 4 }}>
          <strong>Implemented vs. Unsupported Modalities:</strong> Supported: Sentinel-2 optical NDVI difference threshold (<code>NDVI_DIFFERENCE_THRESHOLD</code>). Unavailable / Not Implemented: <strong>NBR</strong>, <strong>Sentinel-1 SAR</strong>, and multi-year persistence metrics.
        </div>
      </div>

      <GeoInvestigationMap
        aoi={snapshot?.investigation.scope.area_of_interest}
        observations={observations}
        changes={changes}
      />

      <div className="card">
        <h3 className="card-title">Satellite Observations ({observations.length})</h3>
        {observations.length === 0 ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>
            No satellite observation records persisted for this investigation yet.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Product ID & Source</th>
                  <th>Acquisition Date</th>
                  <th>Scene Cloud %</th>
                  <th>Resolution & Sensor</th>
                  <th>Status & Provenance</th>
                </tr>
              </thead>
              <tbody>
                {observations.map((obs) => {
                  const sr = obs.structured_result || {};
                  return (
                    <tr key={obs.evidence_id}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{String(sr.product_id || "Unknown product")}</div>
                        <div style={{ fontSize: 12, color: "var(--text-muted)" }}>{obs.provenance.source}</div>
                        <div className="mono" style={{ color: "var(--text-soft)" }}>
                          Collection: {String(sr.collection || "N/A")} · ID: {obs.evidence_id.slice(0, 8)}
                        </div>
                      </td>
                      <td>
                        <div>{String(obs.provenance.relevant_observation_date || "N/A")}</div>
                        <div style={{ fontSize: 11, color: "var(--text-soft)" }}>
                          Retrieved: {obs.provenance.retrieval_timestamp}
                        </div>
                      </td>
                      <td>
                        {typeof sr.cloud_cover_percent === "number"
                          ? `${sr.cloud_cover_percent.toFixed(1)}% (scene-level)`
                          : "Unavailable"}
                      </td>
                      <td>
                        <div>{sr.spatial_resolution_m ? `${sr.spatial_resolution_m} m` : "Unspecified"}</div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          {String(sr.sensor_type || "OPTICAL")}
                        </div>
                      </td>
                      <td>
                        <VerificationBadge status={obs.verification_status} />
                        <div style={{ marginTop: 4, fontSize: 12 }}>
                          {obs.provenance.source_url ? (
                            <SafeExternalLink url={obs.provenance.source_url} label="STAC Source" />
                          ) : (
                            <span className="mono">{obs.provenance.source_file_reference || "N/A"}</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card">
        <h3 className="card-title">Deterministic Change Detection & Raster Provenance ({changes.length})</h3>
        {changes.length === 0 ? (
          <p style={{ color: "var(--text-muted)", margin: 0 }}>
            No deterministic NDVI change calculations recorded yet.
          </p>
        ) : (
          changes.map((chg) => {
            const sr = chg.structured_result || {};
            const raster = (sr.raster as Record<string, unknown>) || {};
            const inputHashes = Array.isArray(sr.input_sha256) ? (sr.input_sha256 as string[]) : [];
            const limitations = Array.isArray(sr.limitations) ? (sr.limitations as string[]) : [];
            const designation = provenance?.status || (typeof sr.data_designation === "string" ? sr.data_designation : "UNKNOWN");
            return (
              <div key={chg.evidence_id} style={{ borderTop: "1px solid var(--border)", paddingTop: 12, marginTop: 12 }}>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 8 }}>
                  <ProvenanceBadge status={designation} labelPrefix="Data Designation" />
                  <VerificationBadge status={chg.verification_status} />
                  <span className="badge badge-neutral">Method: {String(sr.method || chg.method_and_parameters?.method || "N/A")}</span>
                  <span className="mono" style={{ color: "var(--text-soft)" }}>Evidence {chg.evidence_id}</span>
                </div>

                <p style={{ margin: "0 0 10px" }}>{chg.observation_or_exact_text}</p>

                <div className="grid-4" style={{ marginBottom: 12 }}>
                  <div className="stat-card">
                    <div className="stat-label">Valid Pixel Coverage</div>
                    <div className="stat-value">
                      {typeof sr.valid_pixel_fraction === "number"
                        ? `${(sr.valid_pixel_fraction * 100).toFixed(1)}%`
                        : "N/A"}
                    </div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {String(sr.valid_pixels ?? "N/A")} valid / {String(sr.aoi_pixels ?? "N/A")} AOI px
                    </div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Excluded & Cloud Masked</div>
                    <div className="stat-value">{String(sr.excluded_pixels ?? "N/A")}</div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      Cloud masked: {String(sr.cloud_masked_pixels ?? "0")} ({String(sr.cloud_mask_status ?? "N/A")})
                    </div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Potentially Changed Area</div>
                    <div className="stat-value">
                      {typeof sr.percent_valid_area_affected === "number"
                        ? `${sr.percent_valid_area_affected.toFixed(2)}%`
                        : "N/A"}
                    </div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {typeof sr.potential_change_area_m2 === "number"
                        ? `${sr.potential_change_area_m2.toFixed(1)} m²`
                        : "Area N/A"}{" "}
                      (potential vegetation change)
                    </div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Raster Grid & CRS</div>
                    <div className="stat-value" style={{ fontSize: 16 }}>{String(raster.crs || "N/A")}</div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {raster.width && raster.height ? `${raster.width}x${raster.height} px` : "Dimensions N/A"}{" "}
                      · {raster.resolution_x_m ? `${raster.resolution_x_m}m` : ""}
                    </div>
                  </div>
                </div>

                <div className="grid-2">
                  <div>
                    <strong style={{ fontSize: 12 }}>Processing Parameters & Limitations</strong>
                    <ul style={{ margin: "6px 0", paddingLeft: 18, fontSize: 12, color: "var(--text-muted)" }}>
                      {limitations.map((lim, i) => (
                        <li key={i}>{lim}</li>
                      ))}
                    </ul>
                    <pre className="code-block">{JSON.stringify(chg.method_and_parameters, null, 2)}</pre>
                  </div>
                  <div>
                    <strong style={{ fontSize: 12 }}>Input & Output Provenance Hashes (SHA-256)</strong>
                    <div className="code-block" style={{ marginTop: 6 }}>
                      <div>Output SHA-256: {String(sr.output_sha256 || chg.method_and_parameters?.output_sha256 || "N/A")}</div>
                      <div>Input SHA-256 ({inputHashes.length}):</div>
                      {inputHashes.map((h) => (
                        <div key={h}>  - {h}</div>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
