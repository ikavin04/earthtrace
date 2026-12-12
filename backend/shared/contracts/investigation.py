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
    coordinate_reference_system: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^(EPSG:[1-9][0-9]*|WGS84|urn:ogc:def:crs:[A-Za-z0-9._:-]+)$",
    )

    @model_validator(mode="after")
    def validate_geometry_shape(self) -> "AreaOfInterest":
        pairs = list(zip(self.coordinates[::2], self.coordinates[1::2]))
        if any(not math.isfinite(float(value)) for value in self.coordinates):
            raise ValueError("coordinates must be finite")
        if self.geometry_type == "Point":
            if len(self.coordinates) != 2:
                raise ValueError("Point geometry must contain exactly two coordinates")
        elif self.geometry_type == "BoundingBox":
            if len(self.coordinates) != 4:
                raise ValueError("BoundingBox geometry must contain exactly four coordinates")
            min_x, min_y, max_x, max_y = self.coordinates
            if min_x >= max_x or min_y >= max_y:
                raise ValueError("BoundingBox minimum coordinates must precede maximum coordinates")
        else:
            if len(self.coordinates) < 8 or len(self.coordinates) % 2:
                raise ValueError("Polygon must contain at least four closed coordinate pairs")
            if pairs[0] != pairs[-1]:
                raise ValueError("Polygon ring must be closed")
            if len(set(pairs[:-1])) < 3:
                raise ValueError("Polygon ring must contain at least three distinct points")
            vertices = [(float(x), float(y)) for x, y in pairs[:-1]]
            edge_count = len(vertices)
            for first_index in range(edge_count):
                first_start = vertices[first_index]
                first_end = vertices[(first_index + 1) % edge_count]
                for second_index in range(first_index + 1, edge_count):
                    if second_index in {
                        first_index,
                        (first_index + 1) % edge_count,
                    } or (second_index + 1) % edge_count == first_index:
                        continue
                    second_start = vertices[second_index]
                    second_end = vertices[(second_index + 1) % edge_count]
                    if _segments_intersect(
                        first_start,
                        first_end,
                        second_start,
                        second_end,
                    ):
                        raise ValueError("Polygon ring must not self-intersect")
            if sum(
                vertices[index][0] * vertices[(index + 1) % edge_count][1]
                - vertices[(index + 1) % edge_count][0] * vertices[index][1]
                for index in range(edge_count)
            ) == 0:
                raise ValueError("Polygon ring must enclose a non-zero area")

        if self.coordinate_reference_system in {"EPSG:4326", "WGS84"}:
            if any(abs(float(x)) > 180 or abs(float(y)) > 90 for x, y in pairs):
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
