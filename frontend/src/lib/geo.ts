import type { AreaOfInterest } from "./types";

export interface LonLatPoint {
  lon: number;
  lat: number;
}

export interface GeoBounds {
  minLon: number;
  minLat: number;
  maxLon: number;
  maxLat: number;
}

export interface StructuredMapGeometry {
  geometryType: "Point" | "Polygon";
  exterior: LonLatPoint[];
  holes: LonLatPoint[][];
}

function isFinitePair(lon: unknown, lat: unknown, requireWgs84Range = false): boolean {
  if (typeof lon !== "number" || typeof lat !== "number") return false;
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) return false;
  if (requireWgs84Range) {
    if (lon < -180 || lon > 180 || lat < -90 || lat > 90) return false;
  }
  return true;
}

function parseGeoJsonRing(ring: unknown): LonLatPoint[] | null {
  if (!Array.isArray(ring) || ring.length < 4) return null;
  const pts: LonLatPoint[] = [];
  for (const coord of ring) {
    if (!Array.isArray(coord) || coord.length < 2) return null;
    const lon = coord[0];
    const lat = coord[1];
    if (!isFinitePair(lon, lat, true)) return null;
    pts.push({ lon, lat });
  }
  const first = pts[0];
  const last = pts[pts.length - 1];
  if (first.lon !== last.lon || first.lat !== last.lat) return null;
  return pts;
}

/**
 * Parse raw GeoJSON (Point, Polygon, BoundingBox object, or Feature) into distinct
 * exterior and interior hole rings without flattening holes into the exterior sequence.
 */
export function parseRawGeoJsonToMapGeometry(raw: unknown): StructuredMapGeometry | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const geom =
    obj.type === "Feature" && obj.geometry && typeof obj.geometry === "object"
      ? (obj.geometry as Record<string, unknown>)
      : obj;

  if (geom.type === "Point") {
    const coords = geom.coordinates;
    if (!Array.isArray(coords) || coords.length < 2) return null;
    if (!isFinitePair(coords[0], coords[1], true)) return null;
    return {
      geometryType: "Point",
      exterior: [{ lon: coords[0] as number, lat: coords[1] as number }],
      holes: [],
    };
  }

  if (geom.type === "Polygon") {
    const rawRings = geom.coordinates;
    if (!Array.isArray(rawRings) || rawRings.length === 0) return null;
    const exterior = parseGeoJsonRing(rawRings[0]);
    if (!exterior) return null;
    const holes: LonLatPoint[][] = [];
    for (let i = 1; i < rawRings.length; i += 1) {
      const hole = parseGeoJsonRing(rawRings[i]);
      if (!hole) return null;
      holes.push(hole);
    }
    return {
      geometryType: "Polygon",
      exterior,
      holes,
    };
  }

  return null;
}

export function aoiToExteriorPoints(aoi: AreaOfInterest): LonLatPoint[] {
  if (!aoi || !Array.isArray(aoi.coordinates)) return [];
  if (aoi.coordinates.some((n) => typeof n !== "number" || !Number.isFinite(n))) {
    return [];
  }
  if (aoi.geometry_type === "Point") {
    if (aoi.coordinates.length < 2) return [];
    return [{ lon: aoi.coordinates[0], lat: aoi.coordinates[1] }];
  }
  if (aoi.geometry_type === "BoundingBox") {
    if (aoi.coordinates.length !== 4) return [];
    const [minX, minY, maxX, maxY] = aoi.coordinates;
    if (minX >= maxX || minY >= maxY) return [];
    return [
      { lon: minX, lat: minY },
      { lon: maxX, lat: minY },
      { lon: maxX, lat: maxY },
      { lon: minX, lat: maxY },
      { lon: minX, lat: minY },
    ];
  }
  if (aoi.coordinates.length < 6 || aoi.coordinates.length % 2 !== 0) {
    return [];
  }
  const pts: LonLatPoint[] = [];
  for (let i = 0; i + 1 < aoi.coordinates.length; i += 2) {
    pts.push({ lon: aoi.coordinates[i], lat: aoi.coordinates[i + 1] });
  }
  return pts;
}

export function aoiInteriorRings(aoi: AreaOfInterest): LonLatPoint[][] {
  if (!aoi || !Array.isArray(aoi.interior_rings)) return [];
  const out: LonLatPoint[][] = [];
  for (const ring of aoi.interior_rings) {
    if (!Array.isArray(ring) || ring.length < 6 || ring.length % 2 !== 0) continue;
    if (ring.some((n) => typeof n !== "number" || !Number.isFinite(n))) continue;
    const pts: LonLatPoint[] = [];
    for (let i = 0; i + 1 < ring.length; i += 2) {
      pts.push({ lon: ring[i], lat: ring[i + 1] });
    }
    out.push(pts);
  }
  return out;
}

export function areaOfInterestToMapGeometry(aoi: AreaOfInterest): StructuredMapGeometry | null {
  const exterior = aoiToExteriorPoints(aoi);
  if (exterior.length === 0) return null;
  if (aoi.geometry_type === "Point") {
    return {
      geometryType: "Point",
      exterior,
      holes: [],
    };
  }
  if (exterior.length < 3) return null;
  return {
    geometryType: "Polygon",
    exterior,
    holes: aoiInteriorRings(aoi),
  };
}

export function computeBoundsFromRings(rings: LonLatPoint[][]): GeoBounds {
  let minLon = Infinity;
  let minLat = Infinity;
  let maxLon = -Infinity;
  let maxLat = -Infinity;

  for (const ring of rings) {
    for (const pt of ring) {
      if (!Number.isFinite(pt.lon) || !Number.isFinite(pt.lat)) continue;
      if (pt.lon < minLon) minLon = pt.lon;
      if (pt.lon > maxLon) maxLon = pt.lon;
      if (pt.lat < minLat) minLat = pt.lat;
      if (pt.lat > maxLat) maxLat = pt.lat;
    }
  }
  if (!Number.isFinite(minLon)) {
    return { minLon: 77.5, minLat: 12.9, maxLon: 77.65, maxLat: 13.05 };
  }
  const padLon = Math.max((maxLon - minLon) * 0.25, 0.008);
  const padLat = Math.max((maxLat - minLat) * 0.25, 0.008);
  return {
    minLon: minLon - padLon,
    minLat: minLat - padLat,
    maxLon: maxLon + padLon,
    maxLat: maxLat + padLat,
  };
}

export function extractBboxRing(bbox: unknown): LonLatPoint[] | null {
  if (!Array.isArray(bbox) || bbox.length !== 4) return null;
  const nums = bbox.map(Number);
  if (nums.some((n) => !Number.isFinite(n))) return null;
  const [minX, minY, maxX, maxY] = nums;
  return [
    { lon: minX, lat: minY },
    { lon: maxX, lat: minY },
    { lon: maxX, lat: maxY },
    { lon: minX, lat: maxY },
    { lon: minX, lat: minY },
  ];
}

export function buildEvenOddSvgPath(
  exterior: LonLatPoint[],
  holes: LonLatPoint[][],
  toSvg: (pt: LonLatPoint) => { x: number; y: number },
): string {
  const ringToPath = (ring: LonLatPoint[]) => {
    if (ring.length < 3) return "";
    const cmds = ring.map((pt, idx) => {
      const s = toSvg(pt);
      return `${idx === 0 ? "M" : "L"}${s.x.toFixed(1)},${s.y.toFixed(1)}`;
    });
    return `${cmds.join(" ")} Z`;
  };
  return [exterior, ...holes].map(ringToPath).filter(Boolean).join(" ");
}
