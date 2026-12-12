"""Geospatial validation and transformation for satellite areas of interest."""

import math
from typing import cast
from uuid import UUID

from pydantic import ValidationError
from rasterio.crs import CRS
from rasterio.errors import RasterioError
from rasterio.features import is_valid_geom
from rasterio.warp import transform_geom

from shared.contracts import AreaOfInterest

from .errors import SatelliteServiceError


_AREA_CRS = CRS.from_epsg(6933)


def validate_geojson_polygon(
    geometry: dict[str, object],
    *,
    crs: str = "EPSG:4326",
    investigation_id: UUID | None = None,
) -> AreaOfInterest:
    """Validate a raw GeoJSON Polygon without silently repairing invalid rings."""
    if not isinstance(geometry, dict) or geometry.get("type") != "Polygon":
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "GeoJSON AOI must be a Polygon geometry.",
            investigation_id=investigation_id,
        )
    if not is_valid_geom(geometry):
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "GeoJSON AOI failed structural geometry validation.",
            investigation_id=investigation_id,
        )
    raw_rings = geometry.get("coordinates")
    if not isinstance(raw_rings, list) or not raw_rings:
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "GeoJSON Polygon must contain at least an exterior ring.",
            investigation_id=investigation_id,
        )
    flattened_rings: list[tuple[float, ...]] = []
    for ring in raw_rings:
        if not isinstance(ring, list):
            raise SatelliteServiceError(
                "SATELLITE.AOI_INVALID",
                "GeoJSON Polygon rings must be coordinate arrays.",
                investigation_id=investigation_id,
            )
        flat: list[float] = []
        for point in ring:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise SatelliteServiceError(
                    "SATELLITE.AOI_INVALID",
                    "GeoJSON Polygon coordinates must be [x, y] pairs.",
                    investigation_id=investigation_id,
                )
            x, y = point
            if (
                isinstance(x, bool)
                or isinstance(y, bool)
                or not isinstance(x, (int, float))
                or not isinstance(y, (int, float))
            ):
                raise SatelliteServiceError(
                    "SATELLITE.AOI_INVALID",
                    "GeoJSON Polygon coordinates must be numeric.",
                    investigation_id=investigation_id,
                )
            flat.extend((float(x), float(y)))
        flattened_rings.append(tuple(flat))
    try:
        return AreaOfInterest(
            geometry_type="Polygon",
            coordinates=list(flattened_rings[0]),
            interior_rings=tuple(flattened_rings[1:]),
            coordinate_reference_system=crs,
        )
    except ValidationError as exc:
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "GeoJSON AOI geometry failed ring closure, topology, or range checks.",
            investigation_id=investigation_id,
        ) from exc


def geometry_from_aoi(
    area: AreaOfInterest,
    *,
    investigation_id: UUID | None = None,
) -> dict[str, object]:
    try:
        area = AreaOfInterest.model_validate(area.model_dump(mode="python"))
    except ValidationError as exc:
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "AOI geometry or coordinate reference system could not be validated.",
            investigation_id=investigation_id,
        ) from exc
    if area.geometry_type == "Polygon":
        coordinates = [
            [float(x), float(y)]
            for x, y in zip(area.coordinates[::2], area.coordinates[1::2])
        ]
        rings = [coordinates]
        rings.extend(
            [
                [float(x), float(y)]
                for x, y in zip(ring[::2], ring[1::2])
            ]
            for ring in area.interior_rings
        )
    elif area.geometry_type == "BoundingBox":
        min_x, min_y, max_x, max_y = (float(value) for value in area.coordinates)
        rings = [[
            [min_x, min_y],
            [max_x, min_y],
            [max_x, max_y],
            [min_x, max_y],
            [min_x, min_y],
        ]]
    else:
        raise SatelliteServiceError(
            "SATELLITE.AOI_GEOMETRY_UNSUPPORTED",
            "Satellite raster analysis requires a polygon or bounding box.",
            investigation_id=investigation_id,
        )
    geometry: dict[str, object] = {"type": "Polygon", "coordinates": rings}
    if not is_valid_geom(geometry):
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "AOI geometry failed GeoJSON structural validation.",
            investigation_id=investigation_id,
        )
    return geometry


def validate_aoi(
    area: AreaOfInterest,
    *,
    maximum_area_km2: float,
    investigation_id: UUID | None = None,
) -> tuple[dict[str, object], float]:
    try:
        source_crs = CRS.from_string(area.coordinate_reference_system)
        geometry = geometry_from_aoi(area, investigation_id=investigation_id)
        if source_crs.is_geographic:
            _validate_geographic_rings(geometry["coordinates"])
        geographic = transform_geom(source_crs, CRS.from_epsg(4326), geometry)
        _validate_geographic_rings(geographic["coordinates"])
        equal_area = transform_geom(source_crs, _AREA_CRS, geometry)
        area_km2 = _polygon_area(equal_area) / 1_000_000.0
    except SatelliteServiceError:
        raise
    except (RasterioError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise SatelliteServiceError(
            "SATELLITE.AOI_INVALID",
            "AOI geometry or coordinate reference system could not be validated.",
            investigation_id=investigation_id,
        ) from exc

    if not math.isfinite(area_km2) or area_km2 <= 0:
        raise SatelliteServiceError(
            "SATELLITE.AOI_AREA_INVALID",
            "AOI must have a finite, positive area.",
            investigation_id=investigation_id,
        )
    if area_km2 > maximum_area_km2:
        raise SatelliteServiceError(
            "SATELLITE.AOI_TOO_LARGE",
            "AOI exceeds the configured maximum area.",
            investigation_id=investigation_id,
            details={"area_km2": area_km2, "maximum_area_km2": maximum_area_km2},
        )
    return cast(dict[str, object], geometry), area_km2


def transform_aoi(
    area: AreaOfInterest,
    target_crs: CRS,
    *,
    investigation_id: UUID | None = None,
) -> dict[str, object]:
    try:
        source_crs = CRS.from_string(area.coordinate_reference_system)
        return cast(
            dict[str, object],
            transform_geom(
                source_crs,
                target_crs,
                geometry_from_aoi(area, investigation_id=investigation_id),
            ),
        )
    except SatelliteServiceError:
        raise
    except (RasterioError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise SatelliteServiceError(
            "SATELLITE.AOI_TRANSFORM_FAILED",
            "AOI could not be transformed to the raster coordinate reference system.",
            investigation_id=investigation_id,
        ) from exc


def _validate_geographic_rings(rings: object) -> None:
    if not isinstance(rings, list) or not rings:
        raise ValueError("AOI polygon has no rings")
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]:
            raise ValueError("AOI polygon ring must be closed")
        for longitude, latitude in ring:
            if (
                not math.isfinite(longitude)
                or not math.isfinite(latitude)
                or not -180 <= longitude <= 180
                or not -90 <= latitude <= 90
            ):
                raise ValueError("AOI coordinates fall outside geographic bounds")


def _polygon_area(geometry: dict[str, object]) -> float:
    if geometry.get("type") != "Polygon":
        raise ValueError("AOI must be a polygon")
    rings = geometry.get("coordinates")
    if not isinstance(rings, list) or not rings:
        raise ValueError("AOI polygon has no exterior ring")
    areas = []
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 4:
            raise ValueError("AOI polygon ring is invalid")
        if ring[0] != ring[-1]:
            raise ValueError("AOI polygon rings must be closed")
        ring_area = 0.0
        for index, point in enumerate(ring[:-1]):
            following = ring[index + 1]
            if not all(
                math.isfinite(value)
                for value in (point[0], point[1], following[0], following[1])
            ):
                raise ValueError("AOI polygon coordinates must be finite")
            ring_area += point[0] * following[1] - following[0] * point[1]
        ring_magnitude = abs(ring_area) / 2.0
        if not math.isfinite(ring_magnitude) or ring_magnitude <= 0:
            raise ValueError("AOI polygon ring area must be finite and positive")
        areas.append(ring_magnitude)
    return areas[0] - sum(areas[1:])
