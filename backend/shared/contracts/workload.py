"""Workload identity and provenance contracts."""

from enum import Enum
import math
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from pydantic.types import StrictFloat, StrictInt

from .common import utc_datetime


SHA256_PATTERN = r"^[0-9a-f]{64}$"


class DataDesignation(str, Enum):
    SYNTHETIC = "SYNTHETIC"
    REAL = "REAL"


class WorkloadIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workload_id: UUID
    name: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=100)
    data_designation: DataDesignation


class RasterMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    crs: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^(EPSG:[1-9][0-9]*|WGS84|urn:ogc:def:crs:[A-Za-z0-9._:-]+)$",
    )
    width: StrictInt = Field(gt=0)
    height: StrictInt = Field(gt=0)
    resolution_x: StrictFloat = Field(gt=0)
    resolution_y: StrictFloat = Field(gt=0)
    resolution_units: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def require_finite_resolution(self) -> "RasterMetadata":
        if not math.isfinite(self.resolution_x) or not math.isfinite(self.resolution_y):
            raise ValueError("raster resolutions must be finite")
        return self


class WorkloadInputMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    input_id: UUID
    file_name: str = Field(min_length=1, max_length=500)
    sha256: str = Field(pattern=SHA256_PATTERN)
    byte_size: StrictInt = Field(gt=0)
    media_type: str = Field(min_length=1, max_length=200)
    raster: RasterMetadata | None = None


class WorkloadOutputMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    output_id: UUID
    file_name: str = Field(min_length=1, max_length=500)
    sha256: str = Field(pattern=SHA256_PATTERN)
    byte_size: StrictInt = Field(gt=0)
    media_type: str = Field(min_length=1, max_length=200)
    raster: RasterMetadata | None = None


class ExecutionEnvironment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    runtime: str = Field(min_length=1, max_length=200)
    runtime_version: str = Field(min_length=1, max_length=100)
    operating_system: str | None = Field(default=None, max_length=200)
    provider: str | None = Field(default=None, max_length=200)
    sandbox_id: str | None = Field(default=None, max_length=200)
    dependency_versions: dict[str, str] = Field(default_factory=dict)


class WorkloadProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workload: WorkloadIdentity
    source_identifier: str | None = Field(default=None, max_length=500)
    acquisition_start: utc_datetime | None = None
    acquisition_end: utc_datetime | None = None
    inputs: tuple[WorkloadInputMetadata, ...] = Field(default_factory=tuple)
    outputs: tuple[WorkloadOutputMetadata, ...] = Field(default_factory=tuple)
    processing_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    environment: ExecutionEnvironment

    @model_validator(mode="after")
    def validate_real_and_acquisition_fields(self) -> "WorkloadProvenance":
        if self.acquisition_start is not None and self.acquisition_end is not None:
            if self.acquisition_end < self.acquisition_start:
                raise ValueError("acquisition_end must not precede acquisition_start")
        if self.workload.data_designation == DataDesignation.REAL:
            if not self.source_identifier:
                raise ValueError("source_identifier is required for real-data workloads")
            if self.acquisition_start is None or self.acquisition_end is None:
                raise ValueError("acquisition dates are required for real-data workloads")
        return self
