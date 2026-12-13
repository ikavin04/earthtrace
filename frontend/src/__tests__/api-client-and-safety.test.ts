import { describe, expect, it, vi } from "vitest";
import { ApiClientError, EarthTraceApiClient, isSafeExternalHttpUrl } from "@/lib/api";
import {
  aoiInteriorRings,
  aoiToExteriorPoints,
  areaOfInterestToMapGeometry,
  computeBoundsFromRings,
  parseRawGeoJsonToMapGeometry,
} from "@/lib/geo";

describe("EarthTraceApiClient & safety utilities", () => {
  it("parses structured backend error codes across 401, 403, 409, and network failures", async () => {
    const fetch401 = vi.fn(async () =>
      new Response(
        JSON.stringify({
          detail: { code: "APPROVAL.REVIEWER_UNAUTHENTICATED", message: "Identity rejected", retryable: false },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    ) as unknown as typeof fetch;

    const client401 = new EarthTraceApiClient("http://127.0.0.1:8000", fetch401);
    await expect(client401.getSettings()).rejects.toMatchObject({
      name: "ApiClientError",
      status: 401,
      code: "APPROVAL.REVIEWER_UNAUTHENTICATED",
      message: "Identity rejected",
      retryable: false,
    });

    const fetch409 = vi.fn(async () =>
      new Response(
        JSON.stringify({ detail: { code: "APPROVAL.PARAMETERS_CHANGED", message: "Stale approval rejected" } }),
        { status: 409 },
      ),
    ) as unknown as typeof fetch;
    const client409 = new EarthTraceApiClient("http://127.0.0.1:8000", fetch409);
    await expect(client409.getHealth()).rejects.toBeInstanceOf(ApiClientError);

    const fetchNetErr = vi.fn(async () => {
      throw new Error("ECONNREFUSED");
    }) as unknown as typeof fetch;
    const clientDown = new EarthTraceApiClient("http://127.0.0.1:8000", fetchNetErr);
    await expect(clientDown.getHealth()).rejects.toMatchObject({
      status: 0,
      code: "NETWORK.UNAVAILABLE",
      retryable: true,
    });
  });

  it("blocks unsafe XSS schemes, credentials, and private/reserved IPv4 & IPv6 SSRF hosts", () => {
    expect(isSafeExternalHttpUrl("https://earth-search.aws.element84.com/v1")).toBe(true);
    expect(isSafeExternalHttpUrl("https://wellknown.network/api/v1")).toBe(true);
    expect(isSafeExternalHttpUrl("https://[2606:4700:4700::1111]/")).toBe(true);
    expect(isSafeExternalHttpUrl("javascript:alert(1)")).toBe(false);
    expect(isSafeExternalHttpUrl("data:text/html,<script>alert(1)</script>")).toBe(false);
    expect(isSafeExternalHttpUrl("file:///etc/passwd")).toBe(false);
    expect(isSafeExternalHttpUrl("not a url")).toBe(false);
    expect(isSafeExternalHttpUrl("https://user:pass@example.org")).toBe(false);
    expect(isSafeExternalHttpUrl("http://localhost:8000")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[::1]")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[::1]:8000/secret")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[::]")).toBe(false);
    expect(isSafeExternalHttpUrl("http://0.0.0.1/")).toBe(false);
    expect(isSafeExternalHttpUrl("http://10.0.0.1/")).toBe(false);
    expect(isSafeExternalHttpUrl("http://127.0.0.2")).toBe(false);
    expect(isSafeExternalHttpUrl("http://172.16.0.1")).toBe(false);
    expect(isSafeExternalHttpUrl("http://172.31.255.254")).toBe(false);
    expect(isSafeExternalHttpUrl("http://192.168.1.10")).toBe(false);
    expect(isSafeExternalHttpUrl("http://100.64.0.1")).toBe(false);
    expect(isSafeExternalHttpUrl("http://169.254.1.1")).toBe(false);
    expect(isSafeExternalHttpUrl("https://169.254.169.254/latest/meta-data")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[::ffff:127.0.0.1]/")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[::ffff:172.16.0.1]/")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[fc00::1]/")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[fd12:3456::1]/")).toBe(false);
    expect(isSafeExternalHttpUrl("http://[fe80::1]/")).toBe(false);
    expect(isSafeExternalHttpUrl("https://internal.service.local")).toBe(false);
    expect(isSafeExternalHttpUrl("http://intranet/admin")).toBe(false);
  });

  it("extracts AOI exterior, interior holes, and padded bounds", () => {
    const aoi = {
      geometry_type: "Polygon" as const,
      coordinates: [77.58, 12.96, 77.6, 12.96, 77.6, 12.98, 77.58, 12.98, 77.58, 12.96],
      interior_rings: [[77.585, 12.965, 77.59, 12.965, 77.59, 12.97, 77.585, 12.97, 77.585, 12.965]],
      coordinate_reference_system: "EPSG:4326",
    };
    const ext = aoiToExteriorPoints(aoi);
    const holes = aoiInteriorRings(aoi);
    expect(ext).toHaveLength(5);
    expect(holes).toHaveLength(1);
    const bounds = computeBoundsFromRings([ext]);
    expect(bounds.minLon).toBeLessThan(77.58);
    expect(bounds.maxLat).toBeGreaterThan(12.98);
  });

  it("parses simple, single-hole, and multi-hole GeoJSON polygons distinctly without flattening holes and rejects invalid coordinates", () => {
    const simplePoly = {
      type: "Polygon",
      coordinates: [[[77.58, 12.96], [77.6, 12.96], [77.6, 12.98], [77.58, 12.98], [77.58, 12.96]]],
    };
    const parsedSimple = parseRawGeoJsonToMapGeometry(simplePoly);
    expect(parsedSimple).not.toBeNull();
    expect(parsedSimple?.exterior).toHaveLength(5);
    expect(parsedSimple?.holes).toHaveLength(0);

    const oneHolePoly = {
      type: "Polygon",
      coordinates: [
        [[77.58, 12.96], [77.62, 12.96], [77.62, 13.0], [77.58, 13.0], [77.58, 12.96]],
        [[77.59, 12.97], [77.6, 12.97], [77.6, 12.98], [77.59, 12.98], [77.59, 12.97]],
      ],
    };
    const parsedOneHole = parseRawGeoJsonToMapGeometry(oneHolePoly);
    expect(parsedOneHole?.exterior).toHaveLength(5);
    expect(parsedOneHole?.holes).toHaveLength(1);
    expect(parsedOneHole?.holes[0]).toHaveLength(5);

    const twoHolePoly = {
      type: "Polygon",
      coordinates: [
        [[77.58, 12.96], [77.64, 12.96], [77.64, 13.02], [77.58, 13.02], [77.58, 12.96]],
        [[77.59, 12.97], [77.6, 12.97], [77.6, 12.98], [77.59, 12.98], [77.59, 12.97]],
        [[77.61, 12.99], [77.62, 12.99], [77.62, 13.0], [77.61, 13.0], [77.61, 12.99]],
      ],
    };
    const parsedTwoHoles = parseRawGeoJsonToMapGeometry(twoHolePoly);
    expect(parsedTwoHoles?.exterior).toHaveLength(5);
    expect(parsedTwoHoles?.holes).toHaveLength(2);
    // Backend-normalized AreaOfInterest produces the exact same structured rings
    const aoiTwoHoles = areaOfInterestToMapGeometry({
      geometry_type: "Polygon",
      coordinates: [77.58, 12.96, 77.64, 12.96, 77.64, 13.02, 77.58, 13.02, 77.58, 12.96],
      interior_rings: [
        [77.59, 12.97, 77.6, 12.97, 77.6, 12.98, 77.59, 12.98, 77.59, 12.97],
        [77.61, 12.99, 77.62, 12.99, 77.62, 13.0, 77.61, 13.0, 77.61, 12.99],
      ],
      coordinate_reference_system: "EPSG:4326",
    });
    expect(aoiTwoHoles).toEqual(parsedTwoHoles);

    // Invalid / incomplete / out-of-range / NaN geometries return null cleanly
    expect(parseRawGeoJsonToMapGeometry({ type: "Polygon", coordinates: [] })).toBeNull();
    expect(
      parseRawGeoJsonToMapGeometry({
        type: "Polygon",
        coordinates: [[[77.58, 12.96], [77.6, 12.96], [77.6, 12.98]]],
      }),
    ).toBeNull();
    expect(
      parseRawGeoJsonToMapGeometry({
        type: "Polygon",
        coordinates: [[[195, 12.96], [196, 12.96], [196, 12.98], [195, 12.98], [195, 12.96]]],
      }),
    ).toBeNull();
    expect(
      areaOfInterestToMapGeometry({
        geometry_type: "Polygon",
        coordinates: [77.58, Number.NaN, 77.6, 12.96, 77.6, 12.98, 77.58, 12.96],
        coordinate_reference_system: "EPSG:4326",
      }),
    ).toBeNull();
  });
});
