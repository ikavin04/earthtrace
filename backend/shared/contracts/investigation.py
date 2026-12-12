"""Investigation identity, scope and lifecycle contracts."""

from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.types import StrictFloat, StrictInt

from .common import utc_datetime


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
        latitude: list[StrictFloat | StrictInt]
        if self.geometry_type == "Point":
            if len(self.coordinates) != 2:
                raise ValueError("Point geometry must contain exactly two coordinates")
        elif self.geometry_type == "BoundingBox":
            if len(self.coordinates) != 4:
                raise ValueError("BoundingBox geometry must contain exactly four coordinates")
        elif len(self.coordinates) < 6:
            raise ValueError("Polygon geometry must contain at least three coordinate pairs")
        for coordinate in self.coordinates:
            if not isinstance(coordinate, (int, float)):
                raise ValueError("coordinates must be numeric")
            if abs(float(coordinate)) > 180:
                raise ValueError("coordinate values must be between -180 and 180")
        if self.geometry_type in {"Point", "Polygon", "BoundingBox"}:
            latitude = self.coordinates[1::2]
            if any(abs(float(value)) > 90 for value in latitude):
                raise ValueError("latitude values must be between -90 and 90")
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
