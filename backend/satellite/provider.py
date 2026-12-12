"""Earth Search STAC discovery and bounded HTTP request handling."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import time
from collections.abc import Callable
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import ValidationError
from rasterio.crs import CRS

from shared.contracts import SatelliteAsset, SatelliteObservation, SatelliteSearchRequest

from .aoi import transform_aoi, validate_aoi
from .errors import SatelliteServiceError


EARTH_SEARCH_ENDPOINT = "https://earth-search.aws.element84.com/v1/search"
EARTH_SEARCH_PROVIDER = "Earth Search by Element84"
SENTINEL_COLLECTION = "sentinel-2-l2a"
ASSET_HOST = "sentinel-cogs.s3.us-west-2.amazonaws.com"
_REQUEST_TIMEOUT_SECONDS = 30.0
_MAX_RETRY_AFTER_SECONDS = 30.0


class EarthSearchProvider:
    """Public Sentinel-2 STAC provider; data assets are read using HTTPS COG ranges."""

    def __init__(
        self,
        *,
        timeout_seconds: float = _REQUEST_TIMEOUT_SECONDS,
        max_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or max_attempts < 1
            or max_attempts > 5
        ):
            raise ValueError("timeout_seconds and max_attempts are outside their supported range.")
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            follow_redirects=False,
            headers={"Accept": "application/geo+json, application/json"},
        )
        self._max_attempts = max_attempts
        self._sleep = sleep

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "EarthSearchProvider":
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()

    def search(self, request: SatelliteSearchRequest) -> tuple[SatelliteObservation, ...]:
        validate_aoi(
            request.area_of_interest,
            maximum_area_km2=request.maximum_aoi_area_km2,
            investigation_id=request.investigation_id,
        )
        request_geometry = transform_aoi(
            request.area_of_interest,
            CRS.from_epsg(4326),
            investigation_id=request.investigation_id,
        )
        body = {
            "collections": [SENTINEL_COLLECTION],
            "intersects": request_geometry,
            "datetime": (
                f"{_format_datetime(request.start_date)}/{_format_datetime(request.end_date)}"
            ),
            "limit": request.maximum_results,
        }
        response = self._request(body, investigation_id=request.investigation_id)
        try:
            payload = response.json()
        except ValueError as exc:
            raise SatelliteServiceError(
                "SATELLITE.CATALOGUE_INVALID_JSON",
                "Satellite catalogue returned invalid JSON.",
                investigation_id=request.investigation_id,
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            raise SatelliteServiceError(
                "SATELLITE.CATALOGUE_INVALID_RESPONSE",
                "Satellite catalogue response is not a STAC FeatureCollection.",
                investigation_id=request.investigation_id,
            )

        observations = []
        for item in payload["features"]:
            if not isinstance(item, dict):
                continue
            observation = self._parse_item(item, request)
            if observation is not None:
                observations.append(observation)
        return tuple(observations)

    def _request(
        self,
        body: dict[str, object],
        *,
        investigation_id: UUID,
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self._max_attempts):
            try:
                response = self._client.post(EARTH_SEARCH_ENDPOINT, json=body)
            except httpx.RequestError as exc:
                last_error = exc
                if attempt + 1 < self._max_attempts:
                    self._sleep(min(0.5 * (2**attempt), 4.0))
                    continue
                raise SatelliteServiceError(
                    "SATELLITE.CATALOGUE_NETWORK_ERROR",
                    "Satellite catalogue request failed after bounded retries.",
                    investigation_id=investigation_id,
                    retryable=True,
                ) from exc

            if response.status_code == 401 or response.status_code == 403:
                raise SatelliteServiceError(
                    "SATELLITE.CATALOGUE_AUTHENTICATION_FAILED",
                    "Satellite catalogue rejected the request.",
                    investigation_id=investigation_id,
                )
            if response.status_code == 429 or response.status_code >= 500:
                if attempt + 1 < self._max_attempts:
                    delay = _retry_delay(response, attempt)
                    if delay > _MAX_RETRY_AFTER_SECONDS:
                        raise SatelliteServiceError(
                            "SATELLITE.RETRY_AFTER_TOO_LONG",
                            "Catalogue retry delay exceeds the configured retry budget.",
                            investigation_id=investigation_id,
                            retryable=True,
                        )
                    self._sleep(delay)
                    continue
                raise SatelliteServiceError(
                    "SATELLITE.CATALOGUE_TEMPORARILY_UNAVAILABLE",
                    "Satellite catalogue remained unavailable after bounded retries.",
                    investigation_id=investigation_id,
                    retryable=True,
                    details={"http_status": response.status_code},
                )
            if not response.is_success:
                raise SatelliteServiceError(
                    "SATELLITE.CATALOGUE_REQUEST_REJECTED",
                    "Satellite catalogue rejected the search request.",
                    investigation_id=investigation_id,
                    details={"http_status": response.status_code},
                )
            return response
        raise SatelliteServiceError(
            "SATELLITE.CATALOGUE_NETWORK_ERROR",
            "Satellite catalogue request failed.",
            investigation_id=investigation_id,
            retryable=True,
        ) from last_error

    @staticmethod
    def _parse_item(
        item: dict[str, object],
        request: SatelliteSearchRequest,
    ) -> SatelliteObservation | None:
        if item.get("type") != "Feature" or item.get("collection") != SENTINEL_COLLECTION:
            return None
        properties = item.get("properties")
        assets = item.get("assets")
        geometry = item.get("geometry")
        if not isinstance(properties, dict) or not isinstance(assets, dict) or not isinstance(geometry, dict):
            return None
        product_id = item.get("id")
        acquired = properties.get("datetime")
        if not isinstance(product_id, str) or not isinstance(acquired, str):
            return None
        try:
            acquired_at = datetime.fromisoformat(acquired.replace("Z", "+00:00"))
        except ValueError:
            return None
        if acquired_at.tzinfo is None or acquired_at.utcoffset() is None:
            return None
        if acquired_at < request.start_date or acquired_at > request.end_date:
            return None

        cloud_value = properties.get("eo:cloud_cover")
        if (
            isinstance(cloud_value, bool)
            or not isinstance(cloud_value, (int, float))
            or not 0 <= cloud_value <= 100
            or cloud_value > request.maximum_cloud_cover_percent
        ):
            return None

        parsed_assets: dict[str, SatelliteAsset] = {}
        for band in ("red", "nir", "scl"):
            raw_asset = assets.get(band)
            if not isinstance(raw_asset, dict):
                continue
            href = raw_asset.get("href")
            media_type = raw_asset.get("type")
            roles = raw_asset.get("roles")
            if not isinstance(href, str) or not isinstance(media_type, str) or not isinstance(roles, list):
                continue
            if not all(isinstance(role, str) for role in roles):
                continue
            try:
                parsed_assets[band] = SatelliteAsset(
                    href=href,
                    media_type=media_type,
                    roles=tuple(roles),
                )
            except ValidationError:
                continue

        if not {"red", "nir"}.issubset(parsed_assets):
            return None
        item_bbox = item.get("bbox")
        bbox = None
        if (
            isinstance(item_bbox, list)
            and len(item_bbox) == 4
            and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in item_bbox)
        ):
            bbox = tuple(float(value) for value in item_bbox)

        try:
            return SatelliteObservation(
                provider=EARTH_SEARCH_PROVIDER,
                collection=SENTINEL_COLLECTION,
                product_id=product_id,
                acquired_at=acquired_at,
                cloud_cover_percent=float(cloud_value),
                spatial_resolution_m=(
                    float(properties["gsd"])
                    if isinstance(properties.get("gsd"), (int, float))
                    and not isinstance(properties.get("gsd"), bool)
                    else None
                ),
                assets=parsed_assets,
                geometry=geometry,
                bbox=bbox,
                processing_baseline=_optional_string(properties.get("processing:baseline")),
                product_version=_optional_string(properties.get("processing:version")),
                catalogue_item=item,
            )
        except ValidationError:
            return None


def validate_asset_url(
    asset: SatelliteAsset,
    *,
    investigation_id: UUID | None = None,
) -> str:
    parts = urlsplit(str(asset.href))
    if (
        parts.scheme != "https"
        or parts.hostname != ASSET_HOST
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise SatelliteServiceError(
            "SATELLITE.ASSET_URL_REJECTED",
            "Satellite asset URL is not an allowed public Earth Search asset.",
            investigation_id=investigation_id,
        )
    return str(asset.href)


def _format_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            try:
                retry_time = parsedate_to_datetime(retry_after)
                if retry_time.tzinfo is None:
                    retry_time = retry_time.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_time - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return min(0.5 * (2**attempt), 4.0)
