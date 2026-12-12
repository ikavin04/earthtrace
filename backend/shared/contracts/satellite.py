"""Typed contracts for Sentinel-2 discovery, processing, and provenance."""

from enum import Enum
import math
from uuid import UUID, uuid4

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, JsonValue, model_validator
from pydantic.types import StrictFloat, StrictInt
from rasterio.crs import CRS
from rasterio.errors import RasterioError

from .common import utc_datetime
from .investigation import AreaOfInterest
from .workload import DataDesignation


class CloudMaskStatus(str, Enum):
    APPLIED = "APPLIED"
    UNAVAILABLE = "UNAVAILABLE"


class SensorModality(str, Enum):
    OPTICAL = "OPTICAL"
    RADAR = "RADAR"


class SatelliteExecutionStatus(str, Enum):
    SUCCEEDED = "SUCCEEDED"


class SatelliteAsset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    href: AnyHttpUrl
    media_type: str = Field(min_length=1, max_length=200)
    roles: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def require_https(self) -> "SatelliteAsset":
        if self.href.scheme != "https":
            raise ValueError("satellite assets must use HTTPS")
        return self


class SatelliteObservation(BaseModel):
    """A parsed catalogue observation; catalogue presence is not retrieval evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    observation_id: UUID = Field(default_factory=uuid4)
    provider: str = Field(min_length=1, max_length=100)
    collection: str = Field(min_length=1, max_length=200)
    product_id: str = Field(min_length=1, max_length=500)
    sensor_type: SensorModality = SensorModality.OPTICAL
    acquired_at: utc_datetime
    cloud_cover_percent: StrictFloat | None = Field(default=None, ge=0, le=100)
    spatial_resolution_m: StrictFloat | None = Field(default=None, gt=0)
    assets: dict[str, SatelliteAsset]
    geometry: dict[str, JsonValue]
    bbox: tuple[StrictFloat, StrictFloat, StrictFloat, StrictFloat] | None = None
    processing_baseline: str | None = Field(default=None, max_length=100)
    product_version: str | None = Field(default=None, max_length=100)
    catalogue_item: dict[str, JsonValue]

    @model_validator(mode="after")
    def validate_metadata(self) -> "SatelliteObservation":
        if self.acquired_at.utcoffset() is None:
            raise ValueError("acquired_at must be timezone aware")
        if not {"red", "nir"}.issubset(self.assets):
            raise ValueError("Sentinel-2 observation requires red and nir assets")
        if self.bbox is not None:
            min_x, min_y, max_x, max_y = self.bbox
            if min_x >= max_x or min_y >= max_y:
                raise ValueError("observation bbox must be ordered")
        return self


class SatelliteSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    area_of_interest: AreaOfInterest
    start_date: utc_datetime
    end_date: utc_datetime
    maximum_cloud_cover_percent: StrictFloat = Field(default=30.0, ge=0, le=100)
    minimum_temporal_separation_days: StrictInt = Field(default=180, gt=0)
    maximum_aoi_area_km2: StrictFloat = Field(default=25.0, gt=0)
    maximum_results: StrictInt = Field(default=100, gt=0, le=500)
    maximum_pixels: StrictInt = Field(default=500_000, gt=0, le=2_000_000)
    ndvi_change_threshold: StrictFloat = Field(default=0.2, gt=0, le=2)
    minimum_valid_pixels: StrictInt = Field(default=4, ge=2)
    minimum_valid_pixel_fraction: StrictFloat = Field(default=0.5, gt=0, le=1)
    require_cloud_mask: bool = True
    allow_reprojection: bool = False

    @model_validator(mode="after")
    def validate_request(self) -> "SatelliteSearchRequest":
        if self.end_date <= self.start_date:
            raise ValueError("end_date must follow start_date")
        if not math.isfinite(self.maximum_aoi_area_km2):
            raise ValueError("maximum_aoi_area_km2 must be finite")
        if not math.isfinite(self.ndvi_change_threshold):
            raise ValueError("ndvi_change_threshold must be finite")
        if not math.isfinite(self.minimum_valid_pixel_fraction):
            raise ValueError("minimum_valid_pixel_fraction must be finite")
        if self.area_of_interest.geometry_type == "Point":
            raise ValueError("satellite raster analysis requires a polygon or bounding box AOI")
        return self


class SatelliteObservationPair(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    earlier: SatelliteObservation
    later: SatelliteObservation
    temporal_separation_days: StrictInt = Field(gt=0)
    selection_reasons: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    selection_metrics: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_pair(self) -> "SatelliteObservationPair":
        if self.earlier.provider != self.later.provider:
            raise ValueError("observation providers must match")
        if self.earlier.collection != self.later.collection:
            raise ValueError("observation collections must match")
        if self.earlier.acquired_at >= self.later.acquired_at:
            raise ValueError("earlier observation must precede later observation")
        actual_days = (self.later.acquired_at - self.earlier.acquired_at).days
        if actual_days != self.temporal_separation_days:
            raise ValueError("temporal_separation_days does not match acquisition timestamps")
        return self


class SatelliteRasterMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    crs: str = Field(min_length=1, max_length=128)
    width: StrictInt = Field(gt=0)
    height: StrictInt = Field(gt=0)
    resolution_x_m: StrictFloat = Field(gt=0)
    resolution_y_m: StrictFloat = Field(gt=0)

    @model_validator(mode="after")
    def validate_resolution(self) -> "SatelliteRasterMetadata":
        try:
            crs = CRS.from_string(self.crs)
        except (RasterioError, ValueError) as exc:
            raise ValueError("raster CRS must be recognized") from exc
        if not crs.is_projected:
            raise ValueError("raster CRS must be projected for metric resolution fields")
        if not math.isfinite(self.resolution_x_m) or not math.isfinite(self.resolution_y_m):
            raise ValueError("raster resolution must be finite")
        return self


class SatelliteAnalysisResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    analysis_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    data_designation: DataDesignation
    provider: str
    collection: str
    observation_ids: tuple[UUID, UUID]
    product_ids: tuple[str, str]
    acquisition_dates: tuple[utc_datetime, utc_datetime]
    area_of_interest: AreaOfInterest
    raster: SatelliteRasterMetadata
    total_pixels: StrictInt = Field(gt=0)
    aoi_pixels: StrictInt = Field(gt=0)
    valid_pixels: StrictInt = Field(ge=0)
    valid_pixel_fraction: StrictFloat = Field(ge=0, le=1)
    minimum_valid_pixel_fraction: StrictFloat = Field(gt=0, le=1)
    excluded_pixels: StrictInt = Field(ge=0)
    potentially_changed_pixels: StrictInt = Field(ge=0)
    potential_change_area_m2: StrictFloat = Field(ge=0)
    percent_valid_area_affected: StrictFloat = Field(ge=0, le=100)
    ndvi_change_threshold: StrictFloat = Field(gt=0, le=2)
    cloud_mask_status: CloudMaskStatus
    cloud_masked_pixels: StrictInt = Field(ge=0)
    scene_cloud_cover_percent: tuple[
        StrictFloat, StrictFloat
    ] = Field(description="Catalogue scene-level cloud percentages; not AOI pixel coverage.")
    method: str = Field(default="NDVI_DIFFERENCE_THRESHOLD", pattern="^NDVI_DIFFERENCE_THRESHOLD$")
    limitations: tuple[str, ...] = Field(min_length=1)
    input_sha256: tuple[str, ...] = Field(min_length=1)
    output_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    processing_parameters: dict[str, JsonValue]
    dependency_versions: dict[str, str]
    execution_environment: str
    created_at: utc_datetime

    @model_validator(mode="after")
    def validate_metrics(self) -> "SatelliteAnalysisResult":
        if self.valid_pixels + self.excluded_pixels != self.total_pixels:
            raise ValueError("valid_pixels and excluded_pixels must sum to total_pixels")
        if self.total_pixels != self.raster.width * self.raster.height:
            raise ValueError("total_pixels must match raster dimensions")
        if self.aoi_pixels > self.total_pixels:
            raise ValueError("aoi_pixels cannot exceed the raster window pixel count")
        if self.valid_pixels > self.aoi_pixels:
            raise ValueError("valid_pixels cannot exceed the AOI pixel count")
        if self.valid_pixels < 2:
            raise ValueError("analysis results require at least two valid pixels")
        if not math.isfinite(self.valid_pixel_fraction):
            raise ValueError("valid_pixel_fraction must be finite")
        expected_valid_fraction = self.valid_pixels / self.aoi_pixels
        if not math.isclose(
            self.valid_pixel_fraction,
            expected_valid_fraction,
            rel_tol=1e-9,
            abs_tol=1e-9,
        ):
            raise ValueError("valid_pixel_fraction does not match pixel counts")
        if self.valid_pixel_fraction < self.minimum_valid_pixel_fraction:
            raise ValueError("valid pixel coverage is below the requested minimum")
        if self.potentially_changed_pixels > self.valid_pixels:
            raise ValueError("potentially_changed_pixels cannot exceed valid_pixels")
        if self.cloud_masked_pixels > self.excluded_pixels:
            raise ValueError("cloud_masked_pixels cannot exceed excluded_pixels")
        if any(
            not math.isfinite(value) or not 0 <= value <= 100
            for value in self.scene_cloud_cover_percent
        ):
            raise ValueError("scene cloud percentages must be finite and between 0 and 100")
        if len(self.observation_ids) != 2 or len(self.product_ids) != 2:
            raise ValueError("exactly two observations are required")
        if len(self.acquisition_dates) != 2 or self.acquisition_dates[0] >= self.acquisition_dates[1]:
            raise ValueError("acquisition_dates must be ordered")
        if any(not _is_sha256(value) for value in self.input_sha256):
            raise ValueError("input_sha256 values must be lowercase SHA-256 digests")
        expected_hash_count = 6 if self.cloud_mask_status == CloudMaskStatus.APPLIED else 4
        if len(self.input_sha256) != expected_hash_count:
            raise ValueError(
                f"analysis requires {expected_hash_count} input asset hashes"
            )
        if not math.isfinite(self.potential_change_area_m2):
            raise ValueError("potential change area must be finite")
        if not math.isfinite(self.percent_valid_area_affected):
            raise ValueError("affected percentage must be finite")
        expected_percentage = (
            self.potentially_changed_pixels / self.valid_pixels * 100.0
        )
        if not math.isclose(
            self.percent_valid_area_affected,
            expected_percentage,
            rel_tol=1e-9,
            abs_tol=1e-9,
        ):
            raise ValueError("affected percentage does not match pixel counts")
        return self


class SatelliteExecutionResult(BaseModel):
    """Structured result for one completed local satellite-processing lifecycle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: UUID
    status: SatelliteExecutionStatus
    duration_seconds: StrictFloat = Field(ge=0)
    analysis: SatelliteAnalysisResult
    workload_provenance: dict[str, JsonValue]
    evidence_ids: tuple[UUID, ...] = Field(min_length=3)
    completed_at: utc_datetime

    @model_validator(mode="after")
    def validate_execution(self) -> "SatelliteExecutionResult":
        if not math.isfinite(self.duration_seconds):
            raise ValueError("duration_seconds must be finite")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids must be unique")
        workload = self.workload_provenance.get("workload")
        if not isinstance(workload, dict):
            raise ValueError("workload_provenance must contain workload identity")
        if workload.get("data_designation") != self.analysis.data_designation.value:
            raise ValueError("analysis and workload data designations must match")
        return self


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)
