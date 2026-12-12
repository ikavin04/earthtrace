"""Deterministic Sentinel-2 NDVI comparison on locally clipped COG windows."""

from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.errors import RasterioError
from rasterio.features import geometry_mask
from rasterio.warp import reproject

from shared.contracts import (
    CloudMaskStatus,
    DataDesignation,
    SatelliteAnalysisResult,
    SatelliteObservationPair,
    SatelliteRasterMetadata,
    SatelliteSearchRequest,
    SensorModality,
)

from .errors import SatelliteServiceError
from .aoi import transform_aoi
from .retrieval import RetrievedAsset


_CLOUD_OR_INVALID_SCL_CLASSES = (0, 1, 2, 3, 7, 8, 9, 10, 11)
_ANALYSIS_METHOD = "NDVI_DIFFERENCE_THRESHOLD"


class SatelliteRasterProcessor:
    """Calculates potential NDVI change; it does not infer a cause."""

    def process(
        self,
        *,
        pair: SatelliteObservationPair,
        request: SatelliteSearchRequest,
        assets: tuple[RetrievedAsset, ...],
        output_path: str | Path,
        runtime_version: str,
        data_designation: DataDesignation,
    ) -> SatelliteAnalysisResult:
        if not isinstance(data_designation, DataDesignation):
            raise ValueError("data_designation must be an explicit DataDesignation value.")
        if (
            pair.earlier.sensor_type != SensorModality.OPTICAL
            or pair.later.sensor_type != SensorModality.OPTICAL
        ):
            raise SatelliteServiceError(
                "SATELLITE.SENSOR_MODALITY_UNSUPPORTED",
                "Optical NDVI processing requires optical observations; radar observations cannot be processed as optical bands.",
                investigation_id=request.investigation_id,
            )
        expected = {
            (str(pair.earlier.observation_id), "red"),
            (str(pair.earlier.observation_id), "nir"),
            (str(pair.later.observation_id), "red"),
            (str(pair.later.observation_id), "nir"),
        }
        asset_map = {
            (str(asset.observation.observation_id), asset.band): asset for asset in assets
        }
        expected_observations = {
            str(pair.earlier.observation_id): pair.earlier,
            str(pair.later.observation_id): pair.later,
        }
        allowed = expected | {
            (str(pair.earlier.observation_id), "scl"),
            (str(pair.later.observation_id), "scl"),
        }
        if len(asset_map) != len(assets) or set(asset_map) - allowed:
            raise SatelliteServiceError(
                "SATELLITE.INPUT_SET_INVALID",
                "Raster inputs contain duplicate or unsupported observation/band references.",
                investigation_id=request.investigation_id,
            )
        provided_scl = {
            key for key in asset_map if key[1] == "scl"
        }
        scl_keys = {
            (str(pair.earlier.observation_id), "scl"),
            (str(pair.later.observation_id), "scl"),
        }
        if provided_scl and provided_scl != scl_keys:
            raise SatelliteServiceError(
                "SATELLITE.CLOUD_MASK_INPUT_INCOMPLETE",
                "Scene Classification Layer inputs must be present for both dates or neither.",
                investigation_id=request.investigation_id,
            )
        if any(
            asset.observation != expected_observations.get(observation_id)
            for (observation_id, _), asset in asset_map.items()
        ):
            raise SatelliteServiceError(
                "SATELLITE.INPUT_PROVENANCE_MISMATCH",
                "Raster input provenance does not match the selected observation pair.",
                investigation_id=request.investigation_id,
            )
        if not expected.issubset(asset_map):
            raise SatelliteServiceError(
                "SATELLITE.REQUIRED_INPUT_MISSING",
                "NDVI processing requires red and near-infrared rasters for both dates.",
                investigation_id=request.investigation_id,
            )
        has_cloud_mask = scl_keys.issubset(asset_map)
        if request.require_cloud_mask and not has_cloud_mask:
            raise SatelliteServiceError(
                "SATELLITE.CLOUD_MASK_REQUIRED",
                "Cloud masking was required but paired Scene Classification Layer rasters are unavailable.",
                investigation_id=request.investigation_id,
            )

        destination = Path(output_path).resolve()
        if destination.exists():
            raise SatelliteServiceError(
                "SATELLITE.OUTPUT_ALREADY_EXISTS",
                "Refusing to overwrite an existing satellite output file.",
                investigation_id=request.investigation_id,
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            return self._process(
                pair=pair,
                request=request,
                assets=asset_map,
                destination=destination,
                runtime_version=runtime_version,
                has_cloud_mask=has_cloud_mask,
                data_designation=data_designation,
            )
        except SatelliteServiceError:
            destination.unlink(missing_ok=True)
            raise
        except (OSError, RasterioError, ValueError, TypeError, OverflowError) as exc:
            destination.unlink(missing_ok=True)
            raise SatelliteServiceError(
                "SATELLITE.RASTER_PROCESSING_FAILED",
                "Satellite raster processing failed validation or could not complete.",
                investigation_id=request.investigation_id,
            ) from exc

    def _process(
        self,
        *,
        pair: SatelliteObservationPair,
        request: SatelliteSearchRequest,
        assets: dict[tuple[str, str], RetrievedAsset],
        destination: Path,
        runtime_version: str,
        has_cloud_mask: bool,
        data_designation: DataDesignation,
    ) -> SatelliteAnalysisResult:
        for asset in assets.values():
            if not asset.path.is_file() or asset.path.stat().st_size != asset.byte_size:
                raise SatelliteServiceError(
                    "SATELLITE.INPUT_INTEGRITY_FAILED",
                    "A raster input is missing or its byte size has changed.",
                    investigation_id=request.investigation_id,
                )
            if not _is_sha256(asset.sha256) or _sha256_file(asset.path) != asset.sha256:
                raise SatelliteServiceError(
                    "SATELLITE.INPUT_INTEGRITY_FAILED",
                    "A raster input does not match its recorded SHA-256 digest.",
                    investigation_id=request.investigation_id,
                    details={"band": asset.band},
                )
        early_id = str(pair.earlier.observation_id)
        late_id = str(pair.later.observation_id)
        with ExitStack() as stack:
            datasets = {
                key: stack.enter_context(rasterio.open(asset.path))
                for key, asset in assets.items()
            }
            for key, dataset in datasets.items():
                _validate_asset_metadata(assets[key], dataset, request)
            reference = datasets[(early_id, "red")]
            if reference.crs is None or not reference.crs.is_projected:
                raise SatelliteServiceError(
                    "SATELLITE.PROJECTED_CRS_REQUIRED",
                    "Area calculations require a projected raster coordinate reference system.",
                    investigation_id=request.investigation_id,
                )
            reference_crs = reference.crs
            reference_width = reference.width
            reference_height = reference.height
            reference_transform = reference.transform
            reference_profile = reference.profile.copy()
            if reference.width * reference.height > request.maximum_pixels:
                raise SatelliteServiceError(
                    "SATELLITE.AOI_PIXEL_LIMIT",
                    "Reference raster exceeds the configured pixel limit.",
                    investigation_id=request.investigation_id,
                    details={
                        "pixels": reference.width * reference.height,
                        "maximum_pixels": request.maximum_pixels,
                    },
                )
            shape = (reference.height, reference.width)
            projected_aoi = transform_aoi(
                request.area_of_interest,
                reference_crs,
                investigation_id=request.investigation_id,
            )
            aoi_mask = geometry_mask(
                [projected_aoi],
                out_shape=shape,
                transform=reference_transform,
                invert=True,
                all_touched=False,
            )
            aoi_pixels = int(np.count_nonzero(aoi_mask))
            if aoi_pixels == 0:
                raise SatelliteServiceError(
                    "SATELLITE.AOI_NO_PIXELS",
                    "No reference-grid pixel centers fall inside the AOI.",
                    investigation_id=request.investigation_id,
                )
            red_early, mask_red_early = self._aligned_values(
                datasets[(early_id, "red")], reference, request, categorical=False
            )
            nir_early, mask_nir_early = self._aligned_values(
                datasets[(early_id, "nir")], reference, request, categorical=False
            )
            red_late, mask_red_late = self._aligned_values(
                datasets[(late_id, "red")], reference, request, categorical=False
            )
            nir_late, mask_nir_late = self._aligned_values(
                datasets[(late_id, "nir")], reference, request, categorical=False
            )
            valid = (
                ~mask_red_early
                & ~mask_nir_early
                & ~mask_red_late
                & ~mask_nir_late
                & aoi_mask
            )
            cloud_masked_pixels = 0
            if has_cloud_mask:
                scl_early, scl_early_mask = self._aligned_values(
                    datasets[(early_id, "scl")],
                    reference,
                    request,
                    categorical=True,
                )
                scl_late, scl_late_mask = self._aligned_values(
                    datasets[(late_id, "scl")],
                    reference,
                    request,
                    categorical=True,
                )
                cloud_excluded = (
                    np.isin(scl_early, _CLOUD_OR_INVALID_SCL_CLASSES)
                    | np.isin(scl_late, _CLOUD_OR_INVALID_SCL_CLASSES)
                    | scl_early_mask
                    | scl_late_mask
                )
                cloud_masked_pixels = int(np.count_nonzero(valid & cloud_excluded))
                valid &= ~cloud_excluded

            valid &= (
                np.isfinite(red_early)
                & np.isfinite(nir_early)
                & np.isfinite(red_late)
                & np.isfinite(nir_late)
            )
            ndvi_early, denominator_early = _ndvi(red_early, nir_early)
            ndvi_late, denominator_late = _ndvi(red_late, nir_late)
            valid &= (
                denominator_early
                & denominator_late
                & np.isfinite(ndvi_early)
                & np.isfinite(ndvi_late)
            )
            valid_pixels = int(np.count_nonzero(valid))
            valid_pixel_fraction = valid_pixels / aoi_pixels
            if valid_pixels == 0:
                raise SatelliteServiceError(
                    "SATELLITE.NO_VALID_PIXELS",
                    "Zero valid pixels remain after NoData and cloud masking.",
                    investigation_id=request.investigation_id,
                    details={
                        "valid_pixels": valid_pixels,
                        "aoi_pixels": aoi_pixels,
                        "valid_pixel_fraction": valid_pixel_fraction,
                        "minimum_valid_pixels": request.minimum_valid_pixels,
                        "minimum_valid_pixel_fraction": request.minimum_valid_pixel_fraction,
                        "cloud_masked_pixels": cloud_masked_pixels,
                    },
                )
            if valid_pixels < request.minimum_valid_pixels:
                raise SatelliteServiceError(
                    "SATELLITE.INSUFFICIENT_VALID_PIXELS",
                    "Too few valid AOI pixels remain after NoData and cloud masking.",
                    investigation_id=request.investigation_id,
                    details={
                        "valid_pixels": valid_pixels,
                        "aoi_pixels": aoi_pixels,
                        "valid_pixel_fraction": valid_pixel_fraction,
                        "minimum_valid_pixels": request.minimum_valid_pixels,
                        "minimum_valid_pixel_fraction": request.minimum_valid_pixel_fraction,
                        "cloud_masked_pixels": cloud_masked_pixels,
                    },
                )
            if valid_pixel_fraction < request.minimum_valid_pixel_fraction:
                raise SatelliteServiceError(
                    "SATELLITE.VALID_PIXEL_COVERAGE_BELOW_MINIMUM",
                    "Valid AOI pixel coverage is below the configured minimum.",
                    investigation_id=request.investigation_id,
                    details={
                        "valid_pixel_fraction": valid_pixel_fraction,
                        "minimum_valid_pixel_fraction": request.minimum_valid_pixel_fraction,
                        "aoi_pixels": aoi_pixels,
                        "valid_pixels": valid_pixels,
                        "cloud_masked_pixels": cloud_masked_pixels,
                    },
                )

            changed = valid & (
                np.abs(ndvi_late - ndvi_early) >= request.ndvi_change_threshold
            )
            changed_pixels = int(np.count_nonzero(changed))
            total_pixels = int(shape[0] * shape[1])
            excluded_pixels = total_pixels - valid_pixels
            early_cloud_cover = pair.earlier.cloud_cover_percent
            late_cloud_cover = pair.later.cloud_cover_percent
            if early_cloud_cover is None or late_cloud_cover is None:
                raise SatelliteServiceError(
                    "SATELLITE.SCENE_CLOUD_METADATA_MISSING",
                    "Both selected observations must provide scene-level cloud metadata.",
                    investigation_id=request.investigation_id,
                )
            resolution_x_m, resolution_y_m, pixel_area_m2 = _metric_resolution(
                reference_transform, reference_crs
            )
            output = np.full(shape, 255, dtype=np.uint8)
            output[valid] = 0
            output[changed] = 1
            profile = reference_profile.copy()
            profile.update(
                driver="GTiff",
                count=1,
                dtype="uint8",
                nodata=255,
                compress="DEFLATE",
                tiled=False,
            )
            with rasterio.open(destination, "w", **profile) as output_dataset:
                output_dataset.write(output, 1)
                output_dataset.update_tags(
                    data_designation=data_designation.value,
                    method=_ANALYSIS_METHOD,
                    threshold=str(request.ndvi_change_threshold),
                    minimum_valid_pixel_fraction=str(
                        request.minimum_valid_pixel_fraction
                    ),
                    aoi_pixels=str(aoi_pixels),
                    earlier_product_id=pair.earlier.product_id,
                    later_product_id=pair.later.product_id,
                )

        all_inputs = tuple(
            assets[key]
            for key in (
                (early_id, "red"),
                (early_id, "nir"),
                (late_id, "red"),
                (late_id, "nir"),
            )
        )
        if has_cloud_mask:
            all_inputs += tuple(
                assets[key] for key in ((early_id, "scl"), (late_id, "scl"))
            )
        byte_size = destination.stat().st_size
        if byte_size <= 0:
            raise SatelliteServiceError(
                "SATELLITE.OUTPUT_EMPTY",
                "Satellite analysis produced an empty output raster.",
                investigation_id=request.investigation_id,
            )
        output_hash = _sha256_file(destination)
        scl_mask_rule = (
            list(_CLOUD_OR_INVALID_SCL_CLASSES) if has_cloud_mask else []
        )
        parameters = {
            "method": _ANALYSIS_METHOD,
            "ndvi_formula": "(NIR - RED) / (NIR + RED)",
            "change_rule": "absolute NDVI difference >= configured threshold",
            "ndvi_change_threshold": request.ndvi_change_threshold,
            "minimum_valid_pixels": request.minimum_valid_pixels,
            "minimum_valid_pixel_fraction": request.minimum_valid_pixel_fraction,
            "valid_pixel_fraction": valid_pixel_fraction,
            "aoi_pixels": aoi_pixels,
            "scene_cloud_cover_percent": [
                early_cloud_cover,
                late_cloud_cover,
            ],
            "scene_cloud_cover_note": (
                "Catalogue whole-scene eo:cloud_cover; distinct from AOI valid_pixel_fraction."
            ),
            "selection_reasons": list(pair.selection_reasons),
            "selection_limitations": list(pair.limitations),
            "cloud_mask_scl_classes": scl_mask_rule,
            "cloud_mask_status": (
                CloudMaskStatus.APPLIED.value
                if has_cloud_mask
                else CloudMaskStatus.UNAVAILABLE.value
            ),
            "alignment_policy": (
                "nearest-neighbor for SCL; reflectance alignment requires allow_reprojection"
            ),
            "allow_reprojection": request.allow_reprojection,
            "pixel_area_m2": pixel_area_m2,
            "nodata_policy": "source NoData plus pixels outside AOI are excluded",
        }
        return SatelliteAnalysisResult(
            investigation_id=request.investigation_id,
            data_designation=data_designation,
            provider=pair.earlier.provider,
            collection=pair.earlier.collection,
            observation_ids=(pair.earlier.observation_id, pair.later.observation_id),
            product_ids=(pair.earlier.product_id, pair.later.product_id),
            acquisition_dates=(pair.earlier.acquired_at, pair.later.acquired_at),
            area_of_interest=request.area_of_interest,
            raster=SatelliteRasterMetadata(
                crs=reference_crs.to_string(),
                width=reference_width,
                height=reference_height,
                resolution_x_m=resolution_x_m,
                resolution_y_m=resolution_y_m,
            ),
            total_pixels=total_pixels,
            aoi_pixels=aoi_pixels,
            valid_pixels=valid_pixels,
            valid_pixel_fraction=valid_pixel_fraction,
            minimum_valid_pixel_fraction=request.minimum_valid_pixel_fraction,
            excluded_pixels=excluded_pixels,
            potentially_changed_pixels=changed_pixels,
            potential_change_area_m2=changed_pixels * pixel_area_m2,
            percent_valid_area_affected=changed_pixels / valid_pixels * 100,
            ndvi_change_threshold=request.ndvi_change_threshold,
            cloud_mask_status=(
                CloudMaskStatus.APPLIED
                if has_cloud_mask
                else CloudMaskStatus.UNAVAILABLE
            ),
            cloud_masked_pixels=cloud_masked_pixels,
            scene_cloud_cover_percent=(early_cloud_cover, late_cloud_cover),
            limitations=(
                "Thresholded NDVI difference indicates potential spectral change, not its cause.",
                "Seasonal phenology, crop cycles, and plantation harvesting can produce strong NDVI differences without permanent deforestation.",
                "Scene-level catalogue cloud cover does not guarantee AOI-level clarity; AOI valid-pixel coverage is measured after masking.",
                "Results are sensitive to acquisition conditions, atmospheric correction, and Scene Classification Layer (SCL) masking limitations.",
                "This deterministic calculation does not establish deforestation, fire, or legal violations.",
            ),
            input_sha256=tuple(asset.sha256 for asset in all_inputs),
            output_sha256=output_hash,
            processing_parameters=parameters,
            dependency_versions={
                "numpy": np.__version__,
                "rasterio": rasterio.__version__,
            },
            execution_environment=f"Python {runtime_version}",
            created_at=_utc_now(),
        )

    @staticmethod
    def _aligned_values(
        source: rasterio.io.DatasetReader,
        reference: rasterio.io.DatasetReader,
        request: SatelliteSearchRequest,
        *,
        categorical: bool,
    ) -> tuple[np.ndarray, np.ndarray]:
        if source.crs is None or reference.crs is None:
            raise SatelliteServiceError(
                "SATELLITE.RASTER_CRS_MISSING",
                "Raster coordinate reference system is missing.",
                investigation_id=request.investigation_id,
            )
        same_crs = source.crs == reference.crs
        same_grid = (
            same_crs
            and source.transform == reference.transform
            and source.width == reference.width
            and source.height == reference.height
        )
        if not same_crs and not request.allow_reprojection:
            raise SatelliteServiceError(
                "SATELLITE.RASTER_CRS_MISMATCH",
                "Input raster coordinate reference systems differ and reprojection is disabled.",
                investigation_id=request.investigation_id,
            )
        if not same_grid and not categorical and not request.allow_reprojection:
            raise SatelliteServiceError(
                "SATELLITE.RASTER_GRID_MISMATCH",
                "Reflectance raster grids differ and alignment is disabled.",
                investigation_id=request.investigation_id,
            )
        data = source.read(1, masked=True)
        source_mask = np.ma.getmaskarray(data)
        values = np.asarray(data.data, dtype=np.float64)
        scale = source.scales[0] if source.scales else 1.0
        offset = source.offsets[0] if source.offsets else 0.0
        if (
            not math.isfinite(scale)
            or not math.isfinite(offset)
            or (not categorical and scale <= 0)
        ):
            raise SatelliteServiceError(
                "SATELLITE.RASTER_SCALE_INVALID",
                "Reflectance raster scale must be positive and scale/offset finite.",
                investigation_id=request.investigation_id,
            )
        invalid_source = source_mask | ~np.isfinite(values)
        if not categorical:
            values = values * float(scale) + float(offset)
            invalid_source |= ~np.isfinite(values)
        if same_grid:
            return values, invalid_source

        categorical_resampling = Resampling.nearest
        resampling = categorical_resampling if categorical else Resampling.bilinear
        source_nodata = np.nan
        values = values.astype(np.float32, copy=True)
        values[invalid_source] = np.nan
        destination = np.full(
            (reference.height, reference.width),
            np.nan,
            dtype=np.float32,
        )
        reproject(
            source=values,
            destination=destination,
            src_transform=source.transform,
            src_crs=source.crs,
            src_nodata=source_nodata,
            dst_transform=reference.transform,
            dst_crs=reference.crs,
            dst_nodata=np.nan,
            resampling=resampling,
        )
        return destination.astype(np.float64), ~np.isfinite(destination)


def _ndvi(red: np.ndarray, nir: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    denominator = nir + red
    valid = np.isfinite(denominator) & (denominator != 0)
    result = np.full(red.shape, np.nan, dtype=np.float32)
    np.divide(nir - red, denominator, out=result, where=valid)
    return result, valid


def _validate_asset_metadata(
    asset: RetrievedAsset,
    dataset: rasterio.io.DatasetReader,
    request: SatelliteSearchRequest,
) -> None:
    if (
        dataset.count != 1
        or dataset.crs is None
        or dataset.crs.to_string() != asset.crs
        or dataset.width != asset.width
        or dataset.height != asset.height
        or tuple(dataset.transform) != asset.transform
        or dataset.nodata != asset.nodata
        or tuple(dataset.scales) != asset.scales
        or tuple(dataset.offsets) != asset.offsets
    ):
        raise SatelliteServiceError(
            "SATELLITE.INPUT_METADATA_MISMATCH",
            "Raster input metadata does not match its recorded provenance.",
            investigation_id=request.investigation_id,
            details={"band": asset.band},
        )


def _metric_resolution(transform, crs: CRS) -> tuple[float, float, float]:
    if not crs.is_projected:
        raise ValueError("metric pixel area requires a projected CRS")
    _, metres_per_unit = crs.linear_units_factor
    resolution_x = math.hypot(transform.a, transform.d) * metres_per_unit
    resolution_y = math.hypot(transform.b, transform.e) * metres_per_unit
    area = abs(transform.a * transform.e - transform.b * transform.d)
    area *= metres_per_unit * metres_per_unit
    if min(resolution_x, resolution_y, area) <= 0 or not all(
        math.isfinite(value) for value in (resolution_x, resolution_y, area)
    ):
        raise ValueError("raster resolution is invalid")
    return resolution_x, resolution_y, area


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _utc_now():
    return datetime.now(timezone.utc)
