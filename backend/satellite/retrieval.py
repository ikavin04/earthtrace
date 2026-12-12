"""Bounded clipped retrieval of public Sentinel-2 cloud-optimized GeoTIFF assets."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import time
from urllib.parse import urlsplit
from uuid import UUID
from collections.abc import Callable

import httpx
import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.features import bounds, geometry_mask
from rasterio.windows import Window, from_bounds

from shared.contracts import (
    DataDesignation,
    SatelliteAsset,
    SatelliteObservation,
    SatelliteSearchRequest,
)

from .aoi import transform_aoi, validate_aoi
from .errors import SatelliteServiceError
from .provider import ASSET_HOST, validate_asset_url


_TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


@dataclass(frozen=True)
class RetrievedAsset:
    observation: SatelliteObservation
    band: str
    retrieved_at: datetime
    path: Path
    sha256: str
    byte_size: int
    crs: str
    width: int
    height: int
    transform: tuple[float, ...]
    nodata: float | int | None
    scales: tuple[float, ...]
    offsets: tuple[float, ...]


class CogAssetRetriever:
    """Fetch only AOI windows from public, range-readable Earth Search COGs."""

    def __init__(
        self,
        *,
        data_directory: str | Path | None = None,
        timeout_seconds: float = 30.0,
        maximum_output_bytes: int = 32 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        data_designation: DataDesignation = DataDesignation.REAL,
    ) -> None:
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or maximum_output_bytes <= 0
        ):
            raise ValueError("timeout_seconds and maximum_output_bytes must be positive.")
        if not isinstance(data_designation, DataDesignation):
            raise ValueError("data_designation must be an explicit DataDesignation value.")
        self.data_directory = Path(
            data_directory
            or Path(__file__).resolve().parents[1] / "data" / "satellite"
        ).resolve()
        self.timeout_seconds = timeout_seconds
        self.maximum_output_bytes = maximum_output_bytes
        self._sleep = sleep
        self._data_designation = data_designation
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CogAssetRetriever":
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()

    def retrieve(
        self,
        observation: SatelliteObservation,
        band: str,
        request: SatelliteSearchRequest,
        *,
        run_id: str,
    ) -> RetrievedAsset:
        validate_aoi(
            request.area_of_interest,
            maximum_area_km2=request.maximum_aoi_area_km2,
            investigation_id=request.investigation_id,
        )
        if band not in {"red", "nir", "scl", "blue", "green"}:
            raise SatelliteServiceError(
                "SATELLITE.BAND_UNSUPPORTED",
                "Requested Sentinel-2 band is not supported.",
                investigation_id=request.investigation_id,
                details={"band": band},
            )
        try:
            run_id = str(UUID(run_id))
        except (TypeError, ValueError) as exc:
            raise SatelliteServiceError(
                "SATELLITE.RUN_ID_INVALID",
                "Satellite retrieval requires a UUID run identifier.",
                investigation_id=request.investigation_id,
            ) from exc
        asset = observation.assets.get(band)
        if asset is None:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_MISSING",
                f"Required Sentinel-2 {band} asset is unavailable.",
                investigation_id=request.investigation_id,
                details={"product_id": observation.product_id, "band": band},
            )
        url = validate_asset_url(asset, investigation_id=request.investigation_id)
        self._verify_range_access(url, investigation_id=request.investigation_id)

        output_path = (
            self.data_directory
            / run_id
            / str(observation.observation_id)
            / f"{band}.tif"
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise SatelliteServiceError(
                "SATELLITE.INPUT_ALREADY_EXISTS",
                "Refusing to overwrite an existing clipped input raster.",
                investigation_id=request.investigation_id,
                details={"band": band},
            )
        try:
            result = self._read_and_clip(
                observation,
                asset,
                band,
                request,
                output_path,
            )
        except SatelliteServiceError:
            output_path.unlink(missing_ok=True)
            raise
        except (OSError, RasterioError, ValueError, OverflowError) as exc:
            output_path.unlink(missing_ok=True)
            raise SatelliteServiceError(
                "SATELLITE.ASSET_INVALID_RASTER",
                "A retrieved satellite asset could not be opened or clipped safely.",
                investigation_id=request.investigation_id,
                details={"product_id": observation.product_id, "band": band},
            ) from exc

        byte_size = output_path.stat().st_size
        if byte_size <= 0 or byte_size > self.maximum_output_bytes:
            output_path.unlink(missing_ok=True)
            raise SatelliteServiceError(
                "SATELLITE.ASSET_SIZE_LIMIT",
                "Clipped satellite asset exceeds the configured output-size limit.",
                investigation_id=request.investigation_id,
                details={"band": band, "maximum_bytes": self.maximum_output_bytes},
            )
        digest = _sha256_file(output_path)
        return RetrievedAsset(
            observation=observation,
            band=band,
            retrieved_at=datetime.now(timezone.utc),
            path=output_path,
            sha256=digest,
            byte_size=byte_size,
            **result,
        )

    def _verify_range_access(self, url: str, *, investigation_id: UUID) -> None:
        response = None
        for attempt in range(3):
            try:
                response = self._client.get(url, headers={"Range": "bytes=0-15"})
            except httpx.RequestError as exc:
                if attempt < 2:
                    self._sleep(0.5 * (2**attempt))
                    continue
                raise SatelliteServiceError(
                    "SATELLITE.ASSET_NETWORK_ERROR",
                    "Satellite asset range request failed after bounded retries.",
                    investigation_id=investigation_id,
                    retryable=True,
                ) from exc
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            self._sleep(0.5 * (2**attempt))
        if response is None:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_NETWORK_ERROR",
                "Satellite asset range request did not produce a response.",
                investigation_id=investigation_id,
                retryable=True,
            )
        if response.status_code in {429, 500, 502, 503, 504}:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_TEMPORARILY_UNAVAILABLE",
                "Satellite asset provider remained unavailable after bounded retries.",
                investigation_id=investigation_id,
                retryable=True,
                details={"http_status": response.status_code},
            )
        if response.status_code in {401, 403}:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_ACCESS_DENIED",
                "Satellite asset provider denied public access.",
                investigation_id=investigation_id,
            )
        if response.status_code != 206:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_RANGE_UNSUPPORTED",
                "Satellite COG did not honor the bounded HTTP range request.",
                investigation_id=investigation_id,
                details={"http_status": response.status_code},
            )
        content_range = response.headers.get("Content-Range", "")
        if not content_range.startswith("bytes 0-15/") or len(response.content) != 16:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_RANGE_INVALID",
                "Satellite asset returned an invalid range response.",
                investigation_id=investigation_id,
            )
        if response.content[:4] not in _TIFF_SIGNATURES:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_NOT_GEOTIFF",
                "Satellite asset does not have a supported TIFF header.",
                investigation_id=investigation_id,
            )

    def _read_and_clip(
        self,
        observation: SatelliteObservation,
        asset: SatelliteAsset,
        band: str,
        request: SatelliteSearchRequest,
        output_path: Path,
    ) -> dict[str, object]:
        url = validate_asset_url(asset, investigation_id=request.investigation_id)
        parsed_url = urlsplit(url)
        if parsed_url.hostname != ASSET_HOST:
            raise SatelliteServiceError(
                "SATELLITE.ASSET_URL_REJECTED",
                "Satellite asset host is not allowed.",
                investigation_id=request.investigation_id,
            )

        with rasterio.Env(
            GDAL_HTTP_TIMEOUT=max(1, int(math.ceil(self.timeout_seconds))),
            GDAL_HTTP_MAX_RETRY="2",
            GDAL_HTTP_RETRY_DELAY="1",
            GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
            CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
        ):
            with rasterio.open(f"/vsicurl/{url}") as source:
                if source.driver != "GTiff" or source.count != 1 or source.crs is None:
                    raise SatelliteServiceError(
                        "SATELLITE.ASSET_RASTER_METADATA_INVALID",
                        "Satellite asset must be a single-band georeferenced GeoTIFF.",
                        investigation_id=request.investigation_id,
                    )
                projected_aoi = transform_aoi(
                    request.area_of_interest,
                    source.crs,
                    investigation_id=request.investigation_id,
                )
                window = from_bounds(
                    *bounds(projected_aoi),
                    transform=source.transform,
                ).round_offsets().round_lengths()
                window = window.intersection(
                    Window(0, 0, source.width, source.height)
                )
                if window.width <= 0 or window.height <= 0:
                    raise SatelliteServiceError(
                        "SATELLITE.AOI_OUTSIDE_RASTER",
                        "Satellite raster does not overlap the requested AOI.",
                        investigation_id=request.investigation_id,
                    )
                pixels = int(window.width * window.height)
                bytes_per_pixel = np.dtype(source.dtypes[0]).itemsize
                estimated_size = pixels * bytes_per_pixel
                if pixels > request.maximum_pixels or estimated_size > self.maximum_output_bytes:
                    raise SatelliteServiceError(
                        "SATELLITE.AOI_PIXEL_LIMIT",
                        "Clipped raster window exceeds the configured pixel or byte limit.",
                        investigation_id=request.investigation_id,
                        details={
                            "pixels": pixels,
                            "maximum_pixels": request.maximum_pixels,
                            "estimated_bytes": estimated_size,
                            "maximum_bytes": self.maximum_output_bytes,
                        },
                    )

                data = source.read(1, window=window, masked=True)
                clip_transform = source.window_transform(window)
                inside_aoi = geometry_mask(
                    [projected_aoi],
                    out_shape=data.shape,
                    transform=clip_transform,
                    invert=True,
                    all_touched=False,
                )
                mask = np.ma.getmaskarray(data) | ~inside_aoi
                nodata = source.nodata if source.nodata is not None else 0
                clipped = np.asarray(data.data).copy()
                clipped[mask] = nodata

                profile = source.profile.copy()
                profile.update(
                    driver="GTiff",
                    width=int(window.width),
                    height=int(window.height),
                    count=1,
                    transform=clip_transform,
                    nodata=nodata,
                    compress="DEFLATE",
                    tiled=False,
                )
                profile.pop("blockxsize", None)
                profile.pop("blockysize", None)
                with rasterio.open(output_path, "w", **profile) as output:
                    output.write(clipped, 1)
                    output.scales = source.scales
                    output.offsets = source.offsets
                    output.update_tags(
                        data_designation=self._data_designation.value,
                        provider=observation.provider,
                        product_id=observation.product_id,
                        band=band,
                        source_href=url,
                    )
                return {
                    "crs": source.crs.to_string(),
                    "width": int(window.width),
                    "height": int(window.height),
                    "transform": tuple(source.window_transform(window)),
                    "nodata": nodata,
                    "scales": tuple(source.scales),
                    "offsets": tuple(source.offsets),
                }

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
