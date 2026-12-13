"use client";

import React, { useMemo, useRef, useState } from "react";
import { Compass, Crosshair, Layers, LocateFixed, ZoomIn, ZoomOut } from "lucide-react";
import type { AreaOfInterest, EvidenceRecord } from "@/lib/types";
import {
  areaOfInterestToMapGeometry,
  buildEvenOddSvgPath,
  computeBoundsFromRings,
  extractBboxRing,
  parseRawGeoJsonToMapGeometry,
  type LonLatPoint,
} from "@/lib/geo";

interface SatelliteFootprintLayerItem {
  id: string;
  productId: string;
  acquiredAt: string;
  ring: LonLatPoint[];
}

export function GeoInvestigationMap({
  aoi,
  previewGeoJson,
  previewInvalidMessage,
  observations = [],
  changes = [],
  drawMode = "none",
  drawnPoints = [],
  onDrawPoint,
}: {
  aoi?: AreaOfInterest | null;
  previewGeoJson?: unknown;
  previewInvalidMessage?: string | null;
  observations?: EvidenceRecord[];
  changes?: EvidenceRecord[];
  drawMode?: "none" | "Polygon" | "BoundingBox";
  drawnPoints?: LonLatPoint[];
  onDrawPoint?: (pt: LonLatPoint) => void;
}) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState<{ lon: number; lat: number }>({ lon: 0, lat: 0 });
  const [cursorCoord, setCursorCoord] = useState<LonLatPoint | null>(null);
  const [layers, setLayers] = useState({
    graticule: true,
    aoi: true,
    footprints: true,
    changeExtent: true,
  });

  const structuredAoi = useMemo(() => {
    if (aoi) return areaOfInterestToMapGeometry(aoi);
    if (previewGeoJson) return parseRawGeoJsonToMapGeometry(previewGeoJson);
    return null;
  }, [aoi, previewGeoJson]);

  const aoiRing = useMemo(() => structuredAoi?.exterior ?? [], [structuredAoi]);
  const holeRings = useMemo(() => structuredAoi?.holes ?? [], [structuredAoi]);
  const activeGeometryLabel = aoi
    ? aoi.geometry_type
    : structuredAoi
      ? structuredAoi.geometryType
      : "None";

  const footprints: SatelliteFootprintLayerItem[] = useMemo(() => {
    const out: SatelliteFootprintLayerItem[] = [];
    for (const obs of observations) {
      const sr = obs.structured_result || {};
      const ring = extractBboxRing(sr.bbox);
      if (ring) {
        out.push({
          id: obs.evidence_id,
          productId: String(sr.product_id || obs.evidence_id.slice(0, 8)),
          acquiredAt: String(obs.provenance.relevant_observation_date || obs.provenance.retrieval_timestamp),
          ring,
        });
      }
    }
    return out;
  }, [observations]);

  const latestChange = changes.length > 0 ? changes[changes.length - 1] : null;
  const changeExtentRing = useMemo(() => {
    if (!latestChange || aoiRing.length === 0) return [];
    return aoiRing;
  }, [latestChange, aoiRing]);

  // Fit AOI strictly uses the exterior boundary when present, falling back to drawn points or footprints.
  const baseBounds = useMemo(() => {
    if (aoiRing.length > 0) {
      return computeBoundsFromRings([aoiRing]);
    }
    const fallbackRings: LonLatPoint[][] = [];
    if (drawnPoints.length > 0) fallbackRings.push(drawnPoints);
    for (const fp of footprints) fallbackRings.push(fp.ring);
    return computeBoundsFromRings(fallbackRings);
  }, [aoiRing, drawnPoints, footprints]);

  const width = 760;
  const height = 420;

  const spanLon = (baseBounds.maxLon - baseBounds.minLon) / zoom;
  const spanLat = (baseBounds.maxLat - baseBounds.minLat) / zoom;
  const centerLon = (baseBounds.minLon + baseBounds.maxLon) / 2 + pan.lon;
  const centerLat = (baseBounds.minLat + baseBounds.maxLat) / 2 + pan.lat;
  const viewMinLon = centerLon - spanLon / 2;
  const viewMaxLon = centerLon + spanLon / 2;
  const viewMinLat = centerLat - spanLat / 2;
  const viewMaxLat = centerLat + spanLat / 2;

  const approxSpanKm = Math.max(0.05, spanLon * 111.32 * Math.cos((centerLat * Math.PI) / 180));

  const toSvg = (pt: LonLatPoint) => ({
    x: ((pt.lon - viewMinLon) / (viewMaxLon - viewMinLon || 1)) * width,
    y: ((viewMaxLat - pt.lat) / (viewMaxLat - viewMinLat || 1)) * height,
  });

  const fromClientCoords = (clientX: number, clientY: number): LonLatPoint | null => {
    const svg = svgRef.current;
    if (!svg) return null;
    const rect = svg.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const nx = (clientX - rect.left) / rect.width;
    const ny = (clientY - rect.top) / rect.height;
    return {
      lon: Number((viewMinLon + nx * (viewMaxLon - viewMinLon)).toFixed(6)),
      lat: Number((viewMaxLat - ny * (viewMaxLat - viewMinLat)).toFixed(6)),
    };
  };

  const pointsAttr = (ring: LonLatPoint[]) =>
    ring
      .map((p) => {
        const s = toSvg(p);
        return `${s.x.toFixed(1)},${s.y.toFixed(1)}`;
      })
      .join(" ");

  const stepLon = spanLon / 4;
  const stepLat = spanLat / 4;

  return (
    <div className="card">
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 12 }}>
        <div>
          <h3 className="card-title" style={{ marginBottom: 3 }}>
            <Compass size={16} color="var(--accent)" aria-hidden="true" />
            <span>Geospatial Investigation Map</span>
          </h3>
          <span style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
            Deterministic EPSG:4326 vector viewport (keyless offline mode — no external paid basemap dependency).
          </span>
        </div>

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          <button type="button" className="btn btn-sm" onClick={() => setZoom((z) => Math.min(z * 1.4, 16))}>
            <ZoomIn size={13} aria-hidden="true" />
            <span>Zoom +</span>
          </button>
          <button type="button" className="btn btn-sm" onClick={() => setZoom((z) => Math.max(z / 1.4, 0.25))}>
            <ZoomOut size={13} aria-hidden="true" />
            <span>Zoom -</span>
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setPan((p) => ({ ...p, lon: p.lon - spanLon * 0.2 }))}
          >
            West
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setPan((p) => ({ ...p, lon: p.lon + spanLon * 0.2 }))}
          >
            East
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => {
              setZoom(1);
              setPan({ lon: 0, lat: 0 });
            }}
          >
            <LocateFixed size={13} aria-hidden="true" />
            <span>Fit AOI</span>
          </button>
        </div>
      </div>

      {previewInvalidMessage ? (
        <div role="status" className="banner banner-warning" style={{ marginBottom: 10 }}>
          <strong>Preview Unavailable:</strong> {previewInvalidMessage}
        </div>
      ) : null}

      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 12, fontSize: 12 }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontWeight: 600, color: "var(--text-soft)" }}>
          <Layers size={13} aria-hidden="true" />
          Layers:
        </span>
        <label className={`quick-chip ${layers.graticule ? "active" : ""}`}>
          <input
            type="checkbox"
            checked={layers.graticule}
            onChange={(e) => setLayers((l) => ({ ...l, graticule: e.target.checked }))}
            style={{ accentColor: "var(--accent)" }}
          />
          Coordinate Graticule
        </label>
        <label className={`quick-chip ${layers.aoi ? "active" : ""}`}>
          <input
            type="checkbox"
            checked={layers.aoi}
            onChange={(e) => setLayers((l) => ({ ...l, aoi: e.target.checked }))}
            style={{ accentColor: "var(--accent)" }}
          />
          AOI Boundary ({activeGeometryLabel})
        </label>
        <label className={`quick-chip ${layers.footprints ? "active" : ""}`}>
          <input
            type="checkbox"
            checked={layers.footprints}
            onChange={(e) => setLayers((l) => ({ ...l, footprints: e.target.checked }))}
            style={{ accentColor: "var(--accent)" }}
          />
          Satellite Footprints ({footprints.length} available)
        </label>
        <label className={`quick-chip ${layers.changeExtent ? "active" : ""}`}>
          <input
            type="checkbox"
            checked={layers.changeExtent}
            onChange={(e) => setLayers((l) => ({ ...l, changeExtent: e.target.checked }))}
            style={{ accentColor: "var(--accent)" }}
          />
          NDVI Change Extent ({latestChange ? "Persisted output" : "Unavailable"})
        </label>
      </div>

      <div
        style={{
          position: "relative",
          border: "1px solid rgba(52, 211, 153, 0.25)",
          borderRadius: 12,
          overflow: "hidden",
          background: "#07131d",
          boxShadow: "inset 0 0 36px rgba(16, 185, 129, 0.08)",
        }}
      >
        <svg
          ref={svgRef}
          viewBox={`0 0 ${width} ${height}`}
          style={{ width: "100%", height: "auto", display: "block", cursor: drawMode !== "none" ? "crosshair" : "default" }}
          role="img"
          aria-label="Investigation Area of Interest and Observation Map"
          onMouseMove={(e) => setCursorCoord(fromClientCoords(e.clientX, e.clientY))}
          onMouseLeave={() => setCursorCoord(null)}
          onClick={(e) => {
            if (drawMode !== "none" && onDrawPoint) {
              const pt = fromClientCoords(e.clientX, e.clientY);
              if (pt) onDrawPoint(pt);
            }
          }}
        >
          <defs>
            <radialGradient id="earthMapGlow" cx="50%" cy="50%" r="70%">
              <stop offset="0%" stopColor="#0f2938" />
              <stop offset="100%" stopColor="#06111a" />
            </radialGradient>
          </defs>
          <rect x={0} y={0} width={width} height={height} fill="url(#earthMapGlow)" />

          {layers.graticule
            ? Array.from({ length: 5 }).map((_, i) => {
                const lon = viewMinLon + i * stepLon;
                const lat = viewMinLat + i * stepLat;
                const px = (i / 4) * width;
                const py = height - (i / 4) * height;
                return (
                  <g key={i}>
                    <line x1={px} y1={0} x2={px} y2={height} stroke="#173245" strokeDasharray="3 4" strokeWidth={1} />
                    <line x1={0} y1={py} x2={width} y2={py} stroke="#173245" strokeDasharray="3 4" strokeWidth={1} />
                    <text x={px + 6} y={height - 8} fill="#7dd3fc" fontSize={10} opacity={0.78}>
                      {lon.toFixed(3)}°
                    </text>
                    <text x={8} y={Math.max(14, py - 5)} fill="#7dd3fc" fontSize={10} opacity={0.78}>
                      {lat.toFixed(3)}°
                    </text>
                  </g>
                );
              })
            : null}

          {layers.footprints
            ? footprints.map((fp, idx) => (
                <g key={fp.id}>
                  <polygon
                    points={pointsAttr(fp.ring)}
                    fill="rgba(56, 189, 248, 0.08)"
                    stroke="#38bdf8"
                    strokeDasharray="6 4"
                    strokeWidth={1.6}
                  />
                  <text
                    x={toSvg(fp.ring[0]).x + 8}
                    y={toSvg(fp.ring[0]).y + 16 + idx * 14}
                    fill="#bae6fd"
                    fontSize={10.5}
                    fontWeight={600}
                  >
                    {fp.productId} ({fp.acquiredAt.slice(0, 10)})
                  </text>
                </g>
              ))
            : null}

          {layers.changeExtent && latestChange && changeExtentRing.length >= 3 ? (
            <polygon
              points={pointsAttr(changeExtentRing)}
              fill="rgba(245, 158, 11, 0.24)"
              stroke="#f59e0b"
              strokeWidth={2}
            />
          ) : null}

          {layers.aoi && aoiRing.length === 1 ? (
            <g>
              <circle cx={toSvg(aoiRing[0]).x} cy={toSvg(aoiRing[0]).y} r={14} fill="rgba(16, 185, 129, 0.22)" />
              <circle
                cx={toSvg(aoiRing[0]).x}
                cy={toSvg(aoiRing[0]).y}
                r={6}
                fill="#10b981"
                stroke="#ffffff"
                strokeWidth={2}
              />
            </g>
          ) : null}

          {layers.aoi && aoiRing.length >= 3 ? (
            <g>
              {holeRings.length > 0 ? (
                <path
                  data-testid="aoi-cutout-path"
                  d={buildEvenOddSvgPath(aoiRing, holeRings, toSvg)}
                  fillRule="evenodd"
                  fill="rgba(16, 185, 129, 0.17)"
                  stroke="none"
                />
              ) : null}
              <polygon
                data-testid="aoi-exterior-polygon"
                points={pointsAttr(aoiRing)}
                fill={holeRings.length > 0 ? "none" : "rgba(16, 185, 129, 0.17)"}
                stroke="#34d399"
                strokeWidth={2.5}
              />
              {aoiRing.map((pt, idx) => {
                const s = toSvg(pt);
                return <circle key={idx} cx={s.x} cy={s.y} r={3.5} fill="#6ee7b7" stroke="#064e3b" strokeWidth={1} />;
              })}
            </g>
          ) : null}

          {layers.aoi
            ? holeRings.map((hole, idx) => (
                <polygon
                  data-testid="aoi-hole-polygon"
                  key={idx}
                  points={pointsAttr(hole)}
                  fill="none"
                  stroke="#fb7185"
                  strokeDasharray="4 2"
                  strokeWidth={1.6}
                />
              ))
            : null}

          {drawnPoints.length > 0 ? (
            <g>
              <polyline
                points={pointsAttr(drawnPoints)}
                fill="rgba(16, 185, 129, 0.22)"
                stroke="#34d399"
                strokeWidth={2}
              />
              {drawnPoints.map((pt, idx) => {
                const s = toSvg(pt);
                return <circle key={idx} cx={s.x} cy={s.y} r={4.5} fill="#34d399" stroke="#ffffff" strokeWidth={1.5} />;
              })}
            </g>
          ) : null}

          <g transform={`translate(${width - 46}, 26)`}>
            <circle cx={0} cy={0} r={16} fill="rgba(15, 23, 42, 0.72)" stroke="rgba(148, 163, 184, 0.35)" />
            <text x={0} y={4} textAnchor="middle" fill="#34d399" fontSize={11} fontWeight={700}>
              N
            </text>
          </g>
          <g transform={`translate(${width - 155}, ${height - 22})`}>
            <rect x={0} y={0} width={140} height={16} rx={4} fill="rgba(15, 23, 42, 0.75)" />
            <text x={70} y={11.5} textAnchor="middle" fill="#cbd5e1" fontSize={9.5}>
              Viewport ~{approxSpanKm.toFixed(2)} km wide · {zoom.toFixed(1)}x
            </text>
          </g>
        </svg>
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10, marginTop: 12, fontSize: 12 }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 14 }}>
          <span><strong style={{ color: "#059669" }}>■</strong> AOI Exterior</span>
          <span><strong style={{ color: "#e11d48" }}>■</strong> AOI Interior Hole ({holeRings.length})</span>
          <span><strong style={{ color: "#0284c7" }}>---</strong> Satellite Footprint ({footprints.length})</span>
          <span>
            <strong style={{ color: "#d97706" }}>■</strong> Persisted NDVI Change AOI (
            {latestChange
              ? `${Number(latestChange.structured_result?.percent_valid_area_affected ?? 0).toFixed(2)}% valid pixels affected`
              : "None"}
            )
          </span>
        </div>

        <div className="mono" style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "var(--text-muted)" }}>
          <Crosshair size={13} aria-hidden="true" />
          {cursorCoord
            ? `Cursor (EPSG:4326): lon ${cursorCoord.lon}, lat ${cursorCoord.lat}`
            : `View: [${viewMinLon.toFixed(3)}, ${viewMinLat.toFixed(3)}] .. [${viewMaxLon.toFixed(3)}, ${viewMaxLat.toFixed(3)}]`}
        </div>
      </div>

      <div style={{ marginTop: 10, fontSize: 11.5, color: "var(--text-soft)" }}>
        Unavailable layers: NBR (Not Implemented), Sentinel-1 SAR (Not Implemented), Live Permit Polygons (Adapter Only)
      </div>

      {observations.length > 0 ? (
        <div style={{ marginTop: 8, fontSize: 12, color: "var(--text-muted)" }}>
          <strong>Observation acquisition dates:</strong>{" "}
          {observations
            .map(
              (o) =>
                `${String(o.structured_result?.product_id || o.evidence_id.slice(0, 8))} (${String(
                  o.provenance.relevant_observation_date || o.provenance.retrieval_timestamp,
                ).slice(0, 10)})`,
            )
            .join(" · ")}
        </div>
      ) : null}
    </div>
  );
}
