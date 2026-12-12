"""Investigation identity, scope and lifecycle contracts."""

from datetime import datetime
from enum import Enum
import math
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.types import StrictFloat, StrictInt

from .common import utc_datetime


def _orientation(first: tuple[float, float], second: tuple[float, float], third: tuple[float, float]) -> float:
    return (second[0] - first[0]) * (third[1] - first[1]) - (
        second[1] - first[1]
    ) * (third[0] - first[0])


def _on_segment(
    first: tuple[float, float],
    point: tuple[float, float],
    second: tuple[float, float],
) -> bool:
    return (
        min(first[0], second[0]) <= point[0] <= max(first[0], second[0])
        and min(first[1], second[1]) <= point[1] <= max(first[1], second[1])
    )


def _segments_intersect(
    first_start: tuple[float, float],
    first_end: tuple[float, float],
    second_start: tuple[float, float],
    second_end: tuple[float, float],
) -> bool:
    first_orientation = _orientation(first_start, first_end, second_start)
    second_orientation = _orientation(first_start, first_end, second_end)
    third_orientation = _orientation(second_start, second_end, first_start)
    fourth_orientation = _orientation(second_start, second_end, first_end)
    if first_orientation * second_orientation < 0 and third_orientation * fourth_orientation < 0:
        return True
    return (
        (first_orientation == 0 and _on_segment(first_start, second_start, first_end))
        or (second_orientation == 0 and _on_segment(first_start, second_end, first_end))
        or (third_orientation == 0 and _on_segment(second_start, first_start, second_end))
        or (fourth_orientation == 0 and _on_segment(second_start, first_end, second_end))
    )


def _ring_points(coordinates: tuple[StrictFloat | StrictInt, ...], label: str) -> tuple[tuple[float, float], ...]:
    if len(coordinates) < 8 or len(coordinates) % 2:
        raise ValueError(f"{label} must contain at least four closed coordinate pairs")
    pairs = tuple(
        (float(coordinates[index]), float(coordinates[index + 1]))
        for index in range(0, len(coordinates), 2)
    )
    if pairs[0] != pairs[-1]:
        raise ValueError(f"{label} must be closed")
    vertices = pairs[:-1]
    if len(set(vertices)) < 3:
        raise ValueError(f"{label} must contain at least three distinct points")
    if len(set(vertices)) != len(vertices):
        raise ValueError(f"{label} must not contain duplicate vertices")
    edge_count = len(vertices)
    for first_index in range(edge_count):
        first_start = vertices[first_index]
        first_end = vertices[(first_index + 1) % edge_count]
        next_end = vertices[(first_index + 2) % edge_count]
        if _orientation(first_start, first_end, next_end) == 0:
            dot = (first_end[0] - first_start[0]) * (next_end[0] - first_end[0]) + (
                first_end[1] - first_start[1]
            ) * (next_end[1] - first_end[1])
            if dot < 0:
                raise ValueError(f"{label} must not self-intersect")
        for second_index in range(first_index + 1, edge_count):
            if second_index in {first_index, (first_index + 1) % edge_count} or (
                second_index + 1
            ) % edge_count == first_index:
                continue
            if _segments_intersect(
                first_start,
                first_end,
                vertices[second_index],
                vertices[(second_index + 1) % edge_count],
            ):
                raise ValueError(f"{label} must not self-intersect")
    signed_area = sum(
        vertices[index][0] * vertices[(index + 1) % edge_count][1]
        - vertices[(index + 1) % edge_count][0] * vertices[index][1]
        for index in range(edge_count)
    )
    if signed_area == 0:
        raise ValueError(f"{label} must enclose a non-zero area")
    return vertices


def _rings_intersect(
    first: tuple[tuple[float, float], ...],
    second: tuple[tuple[float, float], ...],
) -> bool:
    return any(
        _segments_intersect(
            first[index],
            first[(index + 1) % len(first)],
            second[other_index],
            second[(other_index + 1) % len(second)],
        )
        for index in range(len(first))
        for other_index in range(len(second))
    )


def _point_in_ring(
    point: tuple[float, float],
    ring: tuple[tuple[float, float], ...],
) -> bool:
    x, y = point
    inside = False
    previous = ring[-1]
    for current in ring:
        if (current[1] > y) != (previous[1] > y):
            crossing_x = (previous[0] - current[0]) * (y - current[1]) / (
                previous[1] - current[1]
            ) + current[0]
            if x < crossing_x:
                inside = not inside
        previous = current
    return inside


class InvestigationStatus(str, Enum):
    CREATED = "CREATED"
    PLANNED = "PLANNED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    AUDITING = "AUDITING"
    NEEDS_MORE_EVIDENCE = "NEEDS_MORE_EVIDENCE"
    AWAITING_HUMAN_REVIEW = "AWAITING_HUMAN_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AreaOfInterest(BaseModel):
    """Structurally validated geometry metadata; geospatial validation is handled separately."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    geometry_type: str = Field(pattern=r"^(Point|Polygon|BoundingBox)$")
    coordinates: list[StrictFloat | StrictInt] = Field(min_length=2)
    interior_rings: tuple[tuple[StrictFloat | StrictInt, ...], ...] = ()
    coordinate_reference_system: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^(EPSG:[1-9][0-9]*|WGS84|urn:ogc:def:crs:[A-Za-z0-9._:-]+)$",
    )

    @model_validator(mode="after")
    def validate_geometry_shape(self) -> "AreaOfInterest":
        pairs = list(zip(self.coordinates[::2], self.coordinates[1::2]))
        all_coordinates = self.coordinates + [
            value for ring in self.interior_rings for value in ring
        ]
        if any(not math.isfinite(float(value)) for value in all_coordinates):
            raise ValueError("coordinates must be finite")
        if self.geometry_type == "Point":
            if self.interior_rings:
                raise ValueError("Point geometry cannot contain interior rings")
            if len(self.coordinates) != 2:
                raise ValueError("Point geometry must contain exactly two coordinates")
        elif self.geometry_type == "BoundingBox":
            if self.interior_rings:
                raise ValueError("BoundingBox geometry cannot contain interior rings")
            if len(self.coordinates) != 4:
                raise ValueError("BoundingBox geometry must contain exactly four coordinates")
            min_x, min_y, max_x, max_y = self.coordinates
            if min_x >= max_x or min_y >= max_y:
                raise ValueError("BoundingBox minimum coordinates must precede maximum coordinates")
        else:
            exterior = _ring_points(tuple(self.coordinates), "Polygon exterior ring")
            holes = tuple(
                _ring_points(ring, f"Polygon interior ring {index}")
                for index, ring in enumerate(self.interior_rings)
            )
            for index, hole in enumerate(holes):
                if _rings_intersect(exterior, hole) or not _point_in_ring(hole[0], exterior):
                    raise ValueError("Polygon interior rings must be strictly inside the exterior")
                for other in holes[:index]:
                    if (
                        _rings_intersect(other, hole)
                        or _point_in_ring(hole[0], other)
                        or _point_in_ring(other[0], hole)
                    ):
                        raise ValueError("Polygon interior rings must not overlap or contain each other")

        if self.coordinate_reference_system in {"EPSG:4326", "WGS84"}:
            geographic_pairs = [
                (float(all_coordinates[index]), float(all_coordinates[index + 1]))
                for index in range(0, len(all_coordinates), 2)
            ]
            if any(abs(x) > 180 or abs(y) > 90 for x, y in geographic_pairs):
                raise ValueError("geographic coordinates must use longitude and latitude ranges")
        return self


class InvestigationScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=1, max_length=5000)
    area_of_interest: AreaOfInterest
    requested_start_date: utc_datetime | None = None
    requested_end_date: utc_datetime | None = None

    @model_validator(mode="after")
    def validate_requested_dates(self) -> "InvestigationScope":
        if (
            self.requested_start_date is not None
            and self.requested_end_date is not None
            and self.requested_end_date < self.requested_start_date
        ):
            raise ValueError("requested_end_date must not precede requested_start_date")
        return self


class InvestigationCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: InvestigationScope
    created_by: str = Field(min_length=1, max_length=200)


class InvestigationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID = Field(default_factory=uuid4)
    status: InvestigationStatus
    scope: InvestigationScope
    created_by: str = Field(min_length=1, max_length=200)
    created_at: utc_datetime
    updated_at: utc_datetime

    @model_validator(mode="after")
    def validate_timestamps(self) -> "InvestigationMetadata":
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        return self
