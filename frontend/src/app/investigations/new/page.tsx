"use client";

import React, { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { CheckCircle2, Compass, MapPin, ShieldCheck, Sliders, Sparkles } from "lucide-react";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type { AOIValidateResponse, AreaOfInterest } from "@/lib/types";
import { parseRawGeoJsonToMapGeometry, type LonLatPoint } from "@/lib/geo";
import { GeoInvestigationMap } from "@/components/GeoInvestigationMap";
import { ErrorBanner } from "@/components/StateFeedback";

const SAMPLE_GEOJSON = JSON.stringify(
  {
    type: "Polygon",
    coordinates: [
      [
        [77.58, 12.96],
        [77.59, 12.96],
        [77.59, 12.97],
        [77.58, 12.97],
        [77.58, 12.96],
      ],
    ],
  },
  null,
  2,
);

const PRESET_SCENARIOS = [
  {
    label: "Bengaluru Canopy Fringe",
    title: "Bengaluru Urban-Forest Fringe Canopy Review",
    description: "Assess potential seasonal or clearing vegetation change near southern peri-urban tree cover using Sentinel-2 NDVI.",
    country: "India",
    admin: "Karnataka",
    geojson: SAMPLE_GEOJSON,
  },
  {
    label: "Western Ghats Buffer",
    title: "Western Ghats Watershed Vegetation Study",
    description: "Evaluate multi-month optical vegetation shifts while preserving seasonal monsoon variation hypotheses.",
    country: "India",
    admin: "Western Ghats",
    geojson: JSON.stringify(
      {
        type: "Polygon",
        coordinates: [
          [
            [75.72, 12.41],
            [75.74, 12.41],
            [75.74, 12.43],
            [75.72, 12.43],
            [75.72, 12.41],
          ],
        ],
      },
      null,
      2,
    ),
  },
];

export default function NewInvestigationPage() {
  const router = useRouter();

  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [countryNote, setCountryNote] = useState("");
  const [adminNote, setAdminNote] = useState("");
  const [createdBy, setCreatedBy] = useState("field-investigator");

  const [aoiMode, setAoiMode] = useState<"bbox" | "geojson" | "draw">("geojson");
  const [bboxMinLon, setBboxMinLon] = useState("77.58");
  const [bboxMinLat, setBboxMinLat] = useState("12.96");
  const [bboxMaxLon, setBboxMaxLon] = useState("77.59");
  const [bboxMaxLat, setBboxMaxLat] = useState("12.97");
  const [geojsonText, setGeojsonText] = useState(SAMPLE_GEOJSON);
  const [drawnPoints, setDrawnPoints] = useState<LonLatPoint[]>([]);

  const [startDate, setStartDate] = useState("2025-01-01");
  const [endDate, setEndDate] = useState("2025-12-31");
  const [ndviThreshold, setNdviThreshold] = useState("0.2");
  const [maxCloudCover, setMaxCloudCover] = useState("30");
  const [minSeparationDays, setMinSeparationDays] = useState("180");
  const [runAfterCreate, setRunAfterCreate] = useState(false);

  const [validationResult, setValidationResult] = useState<AOIValidateResponse | null>(null);
  const [validating, setValidating] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const livePreviewState = useMemo(() => {
    if (validationResult?.valid && validationResult.area_of_interest) {
      return {
        aoi: validationResult.area_of_interest,
        previewGeoJson: null,
        invalidMessage: null as string | null,
      };
    }
    if (aoiMode === "bbox") {
      const coords = [Number(bboxMinLon), Number(bboxMinLat), Number(bboxMaxLon), Number(bboxMaxLat)];
      if (coords.every((n) => Number.isFinite(n)) && coords[0] < coords[2] && coords[1] < coords[3]) {
        return {
          aoi: {
            geometry_type: "BoundingBox" as const,
            coordinates: coords,
            coordinate_reference_system: "EPSG:4326",
          },
          previewGeoJson: null,
          invalidMessage: null as string | null,
        };
      }
      return {
        aoi: null,
        previewGeoJson: null,
        invalidMessage: "Incomplete or invalid bounding box coordinates.",
      };
    }
    if (aoiMode === "geojson") {
      try {
        const raw = JSON.parse(geojsonText);
        const structured = parseRawGeoJsonToMapGeometry(raw);
        if (!structured) {
          return {
            aoi: null,
            previewGeoJson: null,
            invalidMessage:
              "GeoJSON must be a valid WGS84 Point or closed Polygon with [lon, lat] rings.",
          };
        }
        return {
          aoi: null,
          previewGeoJson: raw,
          invalidMessage: null as string | null,
        };
      } catch {
        return {
          aoi: null,
          previewGeoJson: null,
          invalidMessage: "Malformed JSON in GeoJSON AOI input.",
        };
      }
    }
    return { aoi: null, previewGeoJson: null, invalidMessage: null as string | null };
  }, [validationResult, aoiMode, bboxMinLon, bboxMinLat, bboxMaxLon, bboxMaxLat, geojsonText]);

  const handleDrawPoint = (pt: LonLatPoint) => {
    setValidationResult(null);
    setDrawnPoints((prev) => [...prev, pt]);
  };

  const applyDrawnPolygon = () => {
    if (drawnPoints.length < 3) {
      setFormError("Draw at least 3 distinct points on the map before closing the polygon.");
      return;
    }
    const closed = [...drawnPoints, drawnPoints[0]];
    const poly = {
      type: "Polygon",
      coordinates: [closed.map((p) => [p.lon, p.lat])],
    };
    setGeojsonText(JSON.stringify(poly, null, 2));
    setFormError(null);
  };

  const buildValidationRequest = (): Record<string, unknown> => {
    if (aoiMode === "bbox") {
      const aoi: AreaOfInterest = {
        geometry_type: "BoundingBox",
        coordinates: [
          Number(bboxMinLon),
          Number(bboxMinLat),
          Number(bboxMaxLon),
          Number(bboxMaxLat),
        ],
        coordinate_reference_system: "EPSG:4326",
      };
      return { area_of_interest: aoi, maximum_area_km2: 25.0 };
    }
    if (aoiMode === "draw") {
      if (drawnPoints.length < 3) {
        throw new Error("Map polygon requires at least 3 drawn vertices.");
      }
      const closed = [...drawnPoints, drawnPoints[0]];
      return {
        geojson: {
          type: "Polygon",
          coordinates: [closed.map((p) => [p.lon, p.lat])],
        },
        crs: "EPSG:4326",
        maximum_area_km2: 25.0,
      };
    }
    const parsed = JSON.parse(geojsonText);
    return { geojson: parsed, crs: "EPSG:4326", maximum_area_km2: 25.0 };
  };

  const handleValidateGeometry = async () => {
    setFormError(null);
    setValidating(true);
    try {
      const payload = buildValidationRequest();
      const res = await defaultApiClient.validateAoi(payload);
      setValidationResult(res);
    } catch (err) {
      setValidationResult({
        valid: false,
        supports_satellite_raster_analysis: false,
        error_code: "FRONTEND.JSON_INVALID",
        message: err instanceof Error ? err.message : "Invalid GeoJSON input.",
      });
    } finally {
      setValidating(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    if (title.trim().length < 3) {
      setFormError("Investigation title must be at least 3 characters.");
      return;
    }
    if (!description.trim()) {
      setFormError("Investigation description is required.");
      return;
    }
    if (!validationResult?.valid || !validationResult.area_of_interest) {
      setFormError("Validate the Area of Interest with the backend validator before starting an investigation.");
      return;
    }
    if (endDate < startDate) {
      setFormError("End date must not precede start date.");
      return;
    }

    const fullDescription = [
      description.trim(),
      countryNote.trim() ? `Reported Country Note (unverified): ${countryNote.trim()}` : "",
      adminNote.trim() ? `Reported Administrative Note (unverified): ${adminNote.trim()}` : "",
    ]
      .filter(Boolean)
      .join("\n");

    setSubmitting(true);
    try {
      const created = await defaultApiClient.createInvestigation({
        created_by: createdBy.trim() || "field-investigator",
        scope: {
          title: title.trim(),
          description: fullDescription,
          area_of_interest: validationResult.area_of_interest,
          requested_start_date: `${startDate}T00:00:00Z`,
          requested_end_date: `${endDate}T23:59:59Z`,
        },
      });

      if (runAfterCreate) {
        await defaultApiClient.runInvestigation(created.investigation_id, {
          start_date: `${startDate}T00:00:00Z`,
          end_date: `${endDate}T23:59:59Z`,
          ndvi_change_threshold: Number(ndviThreshold) || 0.2,
          maximum_cloud_cover_percent: Number(maxCloudCover) || 30,
          minimum_temporal_separation_days: Number(minSeparationDays) || 180,
        });
      }

      router.push(`/investigations/${created.investigation_id}`);
    } catch (err) {
      setFormError(
        err instanceof ApiClientError
          ? `[${err.code}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to create investigation.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fade-in">
      <div className="page-header">
        <div>
          <h2>New Environmental Investigation</h2>
          <p className="page-subtitle">
            Define your study region, review analysis parameters, and validate coordinates deterministically before launching EarthTrace agents.
          </p>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
          <span style={{ fontSize: 12, color: "var(--text-soft)", fontWeight: 600 }}>Quick Templates:</span>
          {PRESET_SCENARIOS.map((preset) => (
            <button
              key={preset.label}
              type="button"
              className="quick-chip"
              onClick={() => {
                setTitle(preset.title);
                setDescription(preset.description);
                setCountryNote(preset.country);
                setAdminNote(preset.admin);
                setAoiMode("geojson");
                setGeojsonText(preset.geojson);
                setValidationResult(null);
              }}
            >
              <Sparkles size={12} aria-hidden="true" />
              <span>{preset.label}</span>
            </button>
          ))}
        </div>
      </div>

      {formError ? <ErrorBanner title="Validation / Submission Error" message={formError} /> : null}

      <form onSubmit={handleSubmit}>
        <div className="grid-2" style={{ alignItems: "start" }}>
          <div>
            <div className="card">
              <h3 className="card-title">
                <Compass size={16} color="var(--accent)" aria-hidden="true" />
                <span>1. Investigation Scope &amp; Jurisdiction Notes</span>
              </h3>
              <div className="field">
                <label htmlFor="inv-title">Title (3–200 chars)</label>
                <input
                  id="inv-title"
                  className="input"
                  required
                  minLength={3}
                  maxLength={200}
                  placeholder="e.g., Bannerghatta Fringe Canopy Change Review"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </div>

              <div className="field">
                <label htmlFor="inv-description">Description &amp; Investigative Purpose</label>
                <textarea
                  id="inv-description"
                  className="textarea"
                  style={{ fontFamily: "var(--sans)", minHeight: 92 }}
                  required
                  placeholder="Describe suspected land-cover change, hypotheses to inspect, and scope constraints..."
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
              </div>

              <div className="grid-2">
                <div className="field">
                  <label htmlFor="inv-country">Country (Optional User Note)</label>
                  <input
                    id="inv-country"
                    className="input"
                    placeholder="e.g., India (verified only via official source)"
                    value={countryNote}
                    onChange={(e) => setCountryNote(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="inv-admin">Administrative Region (Optional)</label>
                  <input
                    id="inv-admin"
                    className="input"
                    placeholder="e.g., Karnataka"
                    value={adminNote}
                    onChange={(e) => setAdminNote(e.target.value)}
                  />
                </div>
              </div>
            </div>

            <div className="card">
              <h3 className="card-title">
                <Sliders size={16} color="#0284c7" aria-hidden="true" />
                <span>2. Time Window &amp; Satellite Parameters</span>
              </h3>

              <div className="grid-3">
                <div className="field">
                  <label htmlFor="inv-start">Start Date</label>
                  <input
                    id="inv-start"
                    type="date"
                    className="input"
                    value={startDate}
                    onChange={(e) => setStartDate(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="inv-end">End Date</label>
                  <input
                    id="inv-end"
                    type="date"
                    className="input"
                    value={endDate}
                    onChange={(e) => setEndDate(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="inv-creator">Investigator ID</label>
                  <input
                    id="inv-creator"
                    className="input"
                    value={createdBy}
                    onChange={(e) => setCreatedBy(e.target.value)}
                  />
                </div>
              </div>

              <div className="grid-3">
                <div className="field">
                  <label htmlFor="inv-ndvi">NDVI Change Threshold</label>
                  <input
                    id="inv-ndvi"
                    type="number"
                    step="0.05"
                    min="0.05"
                    max="2"
                    className="input"
                    value={ndviThreshold}
                    onChange={(e) => setNdviThreshold(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="inv-cloud">Max Scene Cloud %</label>
                  <input
                    id="inv-cloud"
                    type="number"
                    min="0"
                    max="100"
                    className="input"
                    value={maxCloudCover}
                    onChange={(e) => setMaxCloudCover(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="inv-gap">Min Date Gap (days)</label>
                  <input
                    id="inv-gap"
                    type="number"
                    min="1"
                    className="input"
                    value={minSeparationDays}
                    onChange={(e) => setMinSeparationDays(e.target.value)}
                  />
                </div>
              </div>

              <div className="banner banner-info" style={{ marginBottom: 0 }}>
                <strong>Authoritative Data Provenance:</strong> Data designation (<code>REAL</code>, <code>SYNTHETIC</code>, <code>UNKNOWN</code>, or <code>CONFLICTING</code>) is assigned strictly by backend provider verification and is never user-editable.
              </div>
            </div>

            <div className="card">
              <h3 className="card-title">
                <MapPin size={16} color="var(--accent)" aria-hidden="true" />
                <span>3. Area of Interest (AOI) Selection &amp; Validation</span>
              </h3>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
                <button
                  type="button"
                  className={`btn btn-sm ${aoiMode === "geojson" ? "btn-primary" : ""}`}
                  onClick={() => {
                    setAoiMode("geojson");
                    setValidationResult(null);
                  }}
                >
                  GeoJSON Input
                </button>
                <button
                  type="button"
                  className={`btn btn-sm ${aoiMode === "bbox" ? "btn-primary" : ""}`}
                  onClick={() => {
                    setAoiMode("bbox");
                    setValidationResult(null);
                  }}
                >
                  Bounding Box
                </button>
                <button
                  type="button"
                  className={`btn btn-sm ${aoiMode === "draw" ? "btn-primary" : ""}`}
                  onClick={() => {
                    setAoiMode("draw");
                    setValidationResult(null);
                  }}
                >
                  Interactive Map Draw
                </button>
              </div>

              {aoiMode === "geojson" ? (
                <div className="field">
                  <label htmlFor="aoi-geojson">GeoJSON Polygon or Point (EPSG:4326)</label>
                  <textarea
                    id="aoi-geojson"
                    className="textarea"
                    style={{ minHeight: 150 }}
                    value={geojsonText}
                    onChange={(e) => {
                      setGeojsonText(e.target.value);
                      setValidationResult(null);
                    }}
                  />
                </div>
              ) : null}

              {aoiMode === "bbox" ? (
                <div className="grid-2">
                  <div className="field">
                    <label htmlFor="bbox-min-lon">Min Longitude</label>
                    <input id="bbox-min-lon" className="input" value={bboxMinLon} onChange={(e) => { setBboxMinLon(e.target.value); setValidationResult(null); }} />
                  </div>
                  <div className="field">
                    <label htmlFor="bbox-min-lat">Min Latitude</label>
                    <input id="bbox-min-lat" className="input" value={bboxMinLat} onChange={(e) => { setBboxMinLat(e.target.value); setValidationResult(null); }} />
                  </div>
                  <div className="field">
                    <label htmlFor="bbox-max-lon">Max Longitude</label>
                    <input id="bbox-max-lon" className="input" value={bboxMaxLon} onChange={(e) => { setBboxMaxLon(e.target.value); setValidationResult(null); }} />
                  </div>
                  <div className="field">
                    <label htmlFor="bbox-max-lat">Max Latitude</label>
                    <input id="bbox-max-lat" className="input" value={bboxMaxLat} onChange={(e) => { setBboxMaxLat(e.target.value); setValidationResult(null); }} />
                  </div>
                </div>
              ) : null}

              {aoiMode === "draw" ? (
                <div style={{ marginBottom: 14, padding: 12, borderRadius: 10, background: "var(--surface-subtle)", border: "1px solid var(--border)" }}>
                  <p style={{ fontSize: 12.5, color: "var(--text-muted)", marginTop: 0 }}>
                    Click directly on the interactive map preview to place polygon vertices ({drawnPoints.length} vertices placed).
                  </p>
                  <div style={{ display: "flex", gap: 8 }}>
                    <button type="button" className="btn btn-sm" onClick={() => setDrawnPoints([])}>
                      Clear Vertices
                    </button>
                    <button type="button" className="btn btn-sm" onClick={applyDrawnPolygon}>
                      Copy Vertices to GeoJSON
                    </button>
                  </div>
                </div>
              ) : null}

              <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center", marginBottom: 12 }}>
                <button
                  type="button"
                  className="btn"
                  disabled={validating}
                  onClick={() => void handleValidateGeometry()}
                >
                  <ShieldCheck size={15} aria-hidden="true" />
                  <span>{validating ? "Validating via Backend..." : "Validate Geometry via Backend"}</span>
                </button>
              </div>

              {validationResult ? (
                <div
                  role="status"
                  className={`banner ${validationResult.valid ? "banner-success" : "banner-danger"}`}
                >
                  <strong>{validationResult.valid ? "AOI Validated" : "Invalid AOI Rejected"}</strong>
                  {validationResult.error_code ? (
                    <span className="mono" style={{ marginLeft: 8 }}>[{validationResult.error_code}]</span>
                  ) : null}
                  <div style={{ marginTop: 4 }}>{validationResult.message}</div>
                  {validationResult.valid && !validationResult.supports_satellite_raster_analysis ? (
                    <div style={{ marginTop: 4, fontWeight: 600 }}>
                      Warning: Point AOIs cannot execute Sentinel-2 raster NDVI processing (use Polygon or BoundingBox).
                    </div>
                  ) : null}
                </div>
              ) : null}

              <div style={{ borderTop: "1px solid var(--border)", paddingTop: 14, marginTop: 12 }}>
                <label style={{ display: "inline-flex", alignItems: "center", gap: 8, marginBottom: 14, fontSize: 13, fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={runAfterCreate}
                    onChange={(e) => setRunAfterCreate(e.target.checked)}
                  />
                  Start LangGraph 9-agent workflow immediately after creation
                </label>
                <div>
                  <button
                    type="submit"
                    className="btn btn-primary"
                    disabled={submitting || !validationResult?.valid}
                  >
                    <CheckCircle2 size={16} aria-hidden="true" />
                    <span>{submitting ? "Creating Investigation..." : "Create Investigation"}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>

          <div className="sticky-pane">
            <GeoInvestigationMap
              aoi={livePreviewState.aoi}
              previewGeoJson={livePreviewState.previewGeoJson}
              previewInvalidMessage={livePreviewState.invalidMessage}
              drawMode={aoiMode === "draw" ? "Polygon" : "none"}
              drawnPoints={drawnPoints}
              onDrawPoint={handleDrawPoint}
            />
          </div>
        </div>
      </form>
    </div>
  );
}
