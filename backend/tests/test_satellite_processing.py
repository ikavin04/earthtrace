import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import numpy as np
import httpx
import rasterio
from affine import Affine
from pydantic import ValidationError
from rasterio.transform import from_origin

from services.foundation import EarthTraceFoundation
from shared.contracts import (
    AreaOfInterest,
    ClaimType,
    CloudMaskStatus,
    DataDesignation,
    EvidenceType,
    InvestigationCreateInput,
    InvestigationScope,
    MaterialClaim,
    SatelliteAnalysisResult,
    SatelliteAsset,
    SatelliteObservation,
    SatelliteObservationPair,
    SatelliteSearchRequest,
    SensorModality,
    ValidationRequest,
    ValidationStatus,
)
from satellite.errors import SatelliteServiceError
from satellite.aoi import validate_aoi, validate_geojson_polygon
from satellite.processing import SatelliteRasterProcessor
from satellite.provider import EARTH_SEARCH_ENDPOINT, EarthSearchProvider
from satellite.retrieval import CogAssetRetriever, RetrievedAsset
from satellite.selection import select_observation_pair
from satellite.service import SatelliteExecutionService


CRS = "EPSG:32643"
TRANSFORM_10M = from_origin(500000, 40, 10, 10)
TRANSFORM_20M = from_origin(500000, 40, 20, 20)
NOW = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _aoi() -> AreaOfInterest:
    return AreaOfInterest(
        geometry_type="BoundingBox",
        coordinates=[500000.0, 0.0, 500040.0, 40.0],
        coordinate_reference_system=CRS,
    )


def _request(investigation_id=None, **changes) -> SatelliteSearchRequest:
    values = {
        "investigation_id": investigation_id or uuid4(),
        "area_of_interest": _aoi(),
        "start_date": datetime(2022, 1, 1, tzinfo=timezone.utc),
        "end_date": datetime(2025, 1, 1, tzinfo=timezone.utc),
        "minimum_temporal_separation_days": 180,
        "maximum_cloud_cover_percent": 30.0,
        "ndvi_change_threshold": 0.15,
        "require_cloud_mask": True,
    }
    values.update(changes)
    return SatelliteSearchRequest(**values)


def _observation(acquired_at: datetime, product_id: str) -> SatelliteObservation:
    assets = {
        band: SatelliteAsset(
            href=(
                "https://sentinel-cogs.s3.us-west-2.amazonaws.com/"
                f"synthetic/{product_id}/{band}.tif"
            ),
            media_type="image/tiff; application=geotiff",
            roles=("data",),
        )
        for band in ("red", "nir", "scl")
    }
    return SatelliteObservation(
        provider="Earth Search by Element84",
        collection="sentinel-2-l2a",
        product_id=product_id,
        acquired_at=acquired_at,
        cloud_cover_percent=2.0,
        spatial_resolution_m=10.0,
        assets=assets,
        geometry={"type": "Polygon", "coordinates": []},
        catalogue_item={"id": product_id, "type": "Feature"},
    )


def _pair() -> SatelliteObservationPair:
    early = _observation(datetime(2022, 1, 1, tzinfo=timezone.utc), "early")
    late = _observation(datetime(2023, 1, 1, tzinfo=timezone.utc), "late")
    return SatelliteObservationPair(
        earlier=early,
        later=late,
        temporal_separation_days=(late.acquired_at - early.acquired_at).days,
    )


class SyntheticRasterFixture:
    """Tiny synthetic rasters used only to test deterministic processing mechanics."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pair = _pair()
        self.assets = self._create_assets()

    def _create_assets(self) -> tuple[RetrievedAsset, ...]:
        values = {
            ("early", "red"): (np.full((4, 4), 4000, dtype=np.uint16), TRANSFORM_10M),
            ("early", "nir"): (np.full((4, 4), 6000, dtype=np.uint16), TRANSFORM_10M),
            ("late", "red"): (np.full((4, 4), 3000, dtype=np.uint16), TRANSFORM_10M),
            ("late", "nir"): (np.full((4, 4), 7000, dtype=np.uint16), TRANSFORM_10M),
            (
                "early",
                "scl",
            ): (np.array([[8, 4], [4, 4]], dtype=np.uint8), TRANSFORM_20M),
            (
                "late",
                "scl",
            ): (np.array([[4, 4], [4, 4]], dtype=np.uint8), TRANSFORM_20M),
        }
        late_red, _ = values[("late", "red")]
        late_red[3, 3] = 0
        observation_by_id = {
            "early": self.pair.earlier,
            "late": self.pair.later,
        }
        assets = []
        for (period, band), (array, transform) in values.items():
            path = self.directory / f"{period}_{band}.tif"
            nodata = 0
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                width=array.shape[1],
                height=array.shape[0],
                count=1,
                dtype=array.dtype,
                crs=CRS,
                transform=transform,
                nodata=nodata,
            ) as output:
                output.write(array, 1)
            observation = observation_by_id[period]
            assets.append(
                RetrievedAsset(
                    observation=observation,
                    band=band,
                    retrieved_at=NOW,
                    path=path,
                    sha256=_sha256(path),
                    byte_size=path.stat().st_size,
                    crs=CRS,
                    width=array.shape[1],
                    height=array.shape[0],
                    transform=tuple(transform),
                    nodata=nodata,
                    scales=(1.0,),
                    offsets=(0.0,),
                )
            )
        return tuple(assets)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SatelliteObservationSelectionTests(unittest.TestCase):
    def test_selects_low_cloud_temporally_separated_pair_deterministically(self) -> None:
        request = _request()
        candidates = (
            _observation(datetime(2022, 1, 1, tzinfo=timezone.utc), "b"),
            _observation(datetime(2023, 1, 1, tzinfo=timezone.utc), "d"),
            _observation(datetime(2022, 1, 1, tzinfo=timezone.utc), "a"),
            _observation(datetime(2023, 1, 1, tzinfo=timezone.utc), "c"),
        )
        first = select_observation_pair(candidates, request)
        second = select_observation_pair(tuple(reversed(candidates)), request)
        self.assertEqual(first.earlier.product_id, "a")
        self.assertEqual(first.later.product_id, "c")
        self.assertEqual(first, second)

    def test_rejects_pair_below_minimum_gap_or_missing_required_cloud_mask(self) -> None:
        request = _request(minimum_temporal_separation_days=180)
        too_close = (
            _observation(datetime(2022, 1, 1, tzinfo=timezone.utc), "early"),
            _observation(datetime(2022, 2, 1, tzinfo=timezone.utc), "late"),
        )
        with self.assertRaises(SatelliteServiceError) as raised:
            select_observation_pair(too_close, request)
        self.assertEqual(raised.exception.error.code, "SATELLITE.OBSERVATION_PAIR_UNAVAILABLE")

        no_scl = []
        for observation in too_close:
            no_scl.append(
                observation.model_copy(
                    update={"assets": {"red": observation.assets["red"], "nir": observation.assets["nir"]}}
                )
            )
        spaced_without_scl = (
            no_scl[0].model_copy(update={"acquired_at": datetime(2022, 1, 1, tzinfo=timezone.utc)}),
            no_scl[1].model_copy(update={"acquired_at": datetime(2023, 1, 1, tzinfo=timezone.utc)}),
        )
        with self.assertRaises(SatelliteServiceError):
            select_observation_pair(spaced_without_scl, request)

    def test_excludes_observations_outside_requested_date_window(self) -> None:
        request = _request()
        observations = (
            _observation(datetime(2021, 1, 1, tzinfo=timezone.utc), "early"),
            _observation(datetime(2022, 1, 1, tzinfo=timezone.utc), "inside"),
            _observation(datetime(2023, 1, 1, tzinfo=timezone.utc), "later"),
            _observation(datetime(2026, 1, 1, tzinfo=timezone.utc), "future"),
        )
        pair = select_observation_pair(observations, request)
        self.assertEqual(pair.earlier.product_id, "inside")
        self.assertEqual(pair.later.product_id, "later")

    def test_records_selection_reasons_limitations_and_validates_asset_media_type(self) -> None:
        request = _request(require_cloud_mask=True)
        bad_media = _observation(datetime(2022, 1, 1, tzinfo=timezone.utc), "bad-media")
        bad_media = bad_media.model_copy(
            update={
                "assets": {
                    **bad_media.assets,
                    "red": SatelliteAsset(
                        href=bad_media.assets["red"].href,
                        media_type="application/json",
                        roles=("data",),
                    ),
                }
            }
        )
        good_early = _observation(datetime(2022, 2, 1, tzinfo=timezone.utc), "good-early")
        good_late = _observation(datetime(2023, 2, 1, tzinfo=timezone.utc), "good-late")
        pair = select_observation_pair((bad_media, good_early, good_late), request)
        self.assertEqual(pair.earlier.product_id, "good-early")
        self.assertEqual(pair.later.product_id, "good-late")
        self.assertTrue(pair.selection_reasons)
        self.assertTrue(pair.limitations)
        self.assertEqual(pair.selection_metrics["observations_evaluated"], 3)
        self.assertEqual(pair.selection_metrics["eligible_observations"], 2)
        self.assertEqual(
            pair.selection_metrics["rejected_counts"]["invalid_required_assets"],
            1,
        )
        self.assertIs(pair.selection_metrics["aoi_valid_pixel_coverage_verified"], False)
        self.assertTrue(
            any("whole-scene cloud cover" in item for item in pair.limitations)
        )


class SatelliteAOIValidationTests(unittest.TestCase):
    def test_invalid_crs_and_oversized_aoi_fail_explicitly(self) -> None:
        invalid_crs = AreaOfInterest(
            geometry_type="BoundingBox",
            coordinates=[0.0, 0.0, 1.0, 1.0],
            coordinate_reference_system="EPSG:999999",
        )
        with self.assertRaises(SatelliteServiceError) as raised:
            validate_aoi(invalid_crs, maximum_area_km2=25.0)
        self.assertEqual(raised.exception.error.code, "SATELLITE.AOI_INVALID")

        with self.assertRaises(SatelliteServiceError) as raised:
            validate_aoi(_aoi(), maximum_area_km2=0.001)
        self.assertEqual(raised.exception.error.code, "SATELLITE.AOI_TOO_LARGE")

    def test_validates_geojson_holes_and_rejects_malformed_or_degenerate_geometries(self) -> None:
        valid_with_hole = validate_geojson_polygon(
            {
                "type": "Polygon",
                "coordinates": [
                    [[77.50, 12.90], [77.52, 12.90], [77.52, 12.92], [77.50, 12.92], [77.50, 12.90]],
                    [[77.505, 12.905], [77.515, 12.905], [77.515, 12.915], [77.505, 12.915], [77.505, 12.905]],
                ],
            }
        )
        _, area_with_hole = validate_aoi(valid_with_hole, maximum_area_km2=25.0)
        outer_only = AreaOfInterest(
            geometry_type="Polygon",
            coordinates=[77.50, 12.90, 77.52, 12.90, 77.52, 12.92, 77.50, 12.92, 77.50, 12.90],
            coordinate_reference_system="EPSG:4326",
        )
        _, outer_area = validate_aoi(outer_only, maximum_area_km2=25.0)
        self.assertGreater(outer_area, area_with_hole)

        malformed_geometries = [
            {"type": "LineString", "coordinates": [[77.5, 12.9], [77.51, 12.91]]},
            {"type": "Polygon", "coordinates": []},
            # Unclosed ring
            {"type": "Polygon", "coordinates": [[[77.5, 12.9], [77.51, 12.9], [77.51, 12.91], [77.5, 12.91]]]},
            # 3D coordinate instead of [x, y]
            {"type": "Polygon", "coordinates": [[[77.5, 12.9, 100.0], [77.51, 12.9, 100.0], [77.51, 12.91, 100.0], [77.5, 12.9, 100.0]]]},
            # Pinched figure-8 duplicate vertex
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [2.0, 0.0], [1.0, 1.0], [2.0, 2.0], [0.0, 2.0], [1.0, 1.0], [0.0, 0.0]]]},
            # Adjacent collinear foldback spike
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [2.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]]},
            # Degenerate zero-area collinear ring
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [1.0, 0.0], [2.0, 0.0], [3.0, 0.0], [0.0, 0.0]]]},
            # Hole outside exterior
            {
                "type": "Polygon",
                "coordinates": [
                    [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]],
                    [[2.0, 2.0], [2.5, 2.0], [2.5, 2.5], [2.0, 2.5], [2.0, 2.0]],
                ],
            },
            # Hole touching exterior
            {
                "type": "Polygon",
                "coordinates": [
                    [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]],
                    [[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5], [0.0, 0.0]],
                ],
            },
            # Overlapping holes
            {
                "type": "Polygon",
                "coordinates": [
                    [[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0], [0.0, 0.0]],
                    [[0.5, 0.5], [2.0, 0.5], [2.0, 2.0], [0.5, 2.0], [0.5, 0.5]],
                    [[1.5, 1.5], [3.0, 1.5], [3.0, 3.0], [1.5, 3.0], [1.5, 1.5]],
                ],
            },
            # Out-of-range latitude
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [0.1, 0.0], [0.1, 91.0], [0.0, 91.0], [0.0, 0.0]]]},
        ]
        for bad in malformed_geometries:
            with self.subTest(bad=bad):
                with self.assertRaises(SatelliteServiceError) as raised:
                    validate_geojson_polygon(bad)
                self.assertEqual(raised.exception.error.code, "SATELLITE.AOI_INVALID")

        out_of_range_nad83 = AreaOfInterest(
            geometry_type="BoundingBox",
            coordinates=[-185.0, 10.0, -184.0, 11.0],
            coordinate_reference_system="EPSG:4269",
        )
        with self.assertRaises(SatelliteServiceError) as raised:
            validate_aoi(out_of_range_nad83, maximum_area_km2=25.0)
        self.assertEqual(raised.exception.error.code, "SATELLITE.AOI_INVALID")


class SatelliteProviderTests(unittest.TestCase):
    def test_search_uses_stac_contract_and_discards_out_of_scope_items(self) -> None:
        request = SatelliteSearchRequest(
            investigation_id=uuid4(),
            area_of_interest=AreaOfInterest(
                geometry_type="BoundingBox",
                coordinates=[77.5, 12.9, 77.501, 12.901],
                coordinate_reference_system="EPSG:4326",
            ),
            start_date=datetime(2022, 1, 1, tzinfo=timezone.utc),
            end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        )
        item = {
            "type": "Feature",
            "id": "public-item",
            "collection": "sentinel-2-l2a",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[77.5, 12.9], [77.501, 12.9], [77.501, 12.901], [77.5, 12.9]]],
            },
            "properties": {
                "datetime": "2023-01-01T10:00:00Z",
                "eo:cloud_cover": 3,
                "gsd": 10,
            },
            "assets": {
                band: {
                    "href": (
                        "https://sentinel-cogs.s3.us-west-2.amazonaws.com/"
                        f"tiles/2023/{band}.tif"
                    ),
                    "type": "image/tiff; application=geotiff",
                    "roles": ["data"],
                }
                for band in ("red", "nir", "scl")
            },
        }
        captured = {}

        def respond(request_message):
            self.assertEqual(str(request_message.url), EARTH_SEARCH_ENDPOINT)
            captured["body"] = json.loads(request_message.content)
            return httpx.Response(200, json={"type": "FeatureCollection", "features": [item]})

        with EarthSearchProvider(transport=httpx.MockTransport(respond)) as provider:
            observations = provider.search(request)
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0].product_id, "public-item")
        self.assertEqual(observations[0].cloud_cover_percent, 3.0)
        self.assertEqual(captured["body"]["collections"], ["sentinel-2-l2a"])
        self.assertEqual(captured["body"]["limit"], request.maximum_results)
        self.assertEqual(captured["body"]["intersects"]["type"], "Polygon")

    def test_retries_catalogue_rate_limit_with_bounded_attempts(self) -> None:
        request = SatelliteSearchRequest(
            investigation_id=uuid4(),
            area_of_interest=AreaOfInterest(
                geometry_type="BoundingBox",
                coordinates=[77.5, 12.9, 77.501, 12.901],
                coordinate_reference_system="EPSG:4326",
            ),
            start_date=datetime(2022, 1, 1, tzinfo=timezone.utc),
            end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        )
        attempts = []
        delays = []

        def respond(_request):
            attempts.append(1)
            if len(attempts) == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

        with EarthSearchProvider(
            transport=httpx.MockTransport(respond),
            max_attempts=2,
            sleep=delays.append,
        ) as provider:
            self.assertEqual(provider.search(request), ())
        self.assertEqual(len(attempts), 2)
        self.assertEqual(delays, [0.0])


class SatelliteAssetRetrievalTests(unittest.TestCase):
    def test_retries_transient_range_failure_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            responses = [
                httpx.Response(503),
                httpx.Response(
                    206,
                    headers={"Content-Range": "bytes 0-15/128"},
                    content=b"II*\x00" + bytes(12),
                ),
            ]
            requested_ranges = []
            delays = []

            def respond(request_message):
                requested_ranges.append(request_message.headers.get("Range"))
                return responses.pop(0)

            retriever = CogAssetRetriever(
                data_directory=Path(temporary),
                transport=httpx.MockTransport(respond),
                sleep=delays.append,
            )
            try:
                retriever._verify_range_access(
                    "https://sentinel-cogs.s3.us-west-2.amazonaws.com/asset.tif",
                    investigation_id=uuid4(),
                )
            finally:
                retriever.close()
            self.assertEqual(requested_ranges, ["bytes=0-15", "bytes=0-15"])
            self.assertEqual(delays, [0.5])

    def test_requires_http_range_response_before_attempting_raster_read(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fixture = SyntheticRasterFixture(Path(temporary) / "inputs")
            observation = fixture.pair.earlier
            requested_headers = []

            def respond(request_message):
                requested_headers.append(request_message.headers.get("Range"))
                return httpx.Response(200, content=b"whole file response")

            retriever = CogAssetRetriever(
                data_directory=Path(temporary) / "outputs",
                transport=httpx.MockTransport(respond),
            )
            try:
                with self.assertRaises(SatelliteServiceError) as raised:
                    retriever.retrieve(
                        observation,
                        "red",
                        _request(),
                        run_id=str(uuid4()),
                    )
                self.assertEqual(
                    raised.exception.error.code,
                    "SATELLITE.ASSET_RANGE_UNSUPPORTED",
                )
                self.assertEqual(requested_headers, ["bytes=0-15"])
            finally:
                retriever.close()

    def test_rejects_non_allowlisted_asset_host_before_network_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            observation = _observation(NOW, "untrusted")
            observation = observation.model_copy(
                update={
                    "assets": {
                        **observation.assets,
                        "red": SatelliteAsset(
                            href="https://attacker.example/file.tif",
                            media_type="image/tiff",
                            roles=("data",),
                        ),
                    }
                }
            )
            retriever = CogAssetRetriever(
                data_directory=Path(temporary),
                transport=httpx.MockTransport(
                    lambda _request: self.fail("untrusted URL should not make a request")
                ),
            )
            try:
                with self.assertRaises(SatelliteServiceError) as raised:
                    retriever.retrieve(
                        observation,
                        "red",
                        _request(),
                        run_id=str(uuid4()),
                    )
                self.assertEqual(raised.exception.error.code, "SATELLITE.ASSET_URL_REJECTED")
            finally:
                retriever.close()


class SatelliteRasterProcessingTests(unittest.TestCase):
    def test_synthetic_ndvi_result_masks_cloud_and_nodata_pixels(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            fixture = SyntheticRasterFixture(directory / "inputs")
            output_path = directory / "changed_pixels.tif"
            result = SatelliteRasterProcessor().process(
                pair=fixture.pair,
                request=_request(),
                assets=fixture.assets,
                output_path=output_path,
                runtime_version="3.10.11",
                data_designation=DataDesignation.SYNTHETIC,
            )
            self.assertEqual(result.data_designation.value, "SYNTHETIC")
            self.assertEqual(result.total_pixels, 16)
            self.assertEqual(result.valid_pixels, 11)
            self.assertEqual(result.excluded_pixels, 5)
            self.assertEqual(result.cloud_masked_pixels, 4)
            self.assertEqual(result.potentially_changed_pixels, 11)
            self.assertAlmostEqual(result.percent_valid_area_affected, 100.0)
            self.assertEqual(result.cloud_mask_status, CloudMaskStatus.APPLIED)
            self.assertTrue(output_path.is_file())
            self.assertEqual(result.output_sha256, _sha256(output_path))

    def test_fails_when_cloud_mask_is_required_but_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fixture = SyntheticRasterFixture(Path(temporary) / "inputs")
            without_scl = tuple(asset for asset in fixture.assets if asset.band != "scl")
            with self.assertRaises(SatelliteServiceError) as raised:
                SatelliteRasterProcessor().process(
                    pair=fixture.pair,
                    request=_request(),
                    assets=without_scl,
                    output_path=Path(temporary) / "result.tif",
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(raised.exception.error.code, "SATELLITE.CLOUD_MASK_REQUIRED")

    def test_zero_valid_pixels_is_an_explicit_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fixture = SyntheticRasterFixture(Path(temporary) / "inputs")
            all_cloud = []
            for asset in fixture.assets:
                if asset.band == "scl":
                    path = asset.path.with_name(f"all_cloud_{asset.path.name}")
                    with rasterio.open(
                        path,
                        "w",
                        driver="GTiff",
                        width=2,
                        height=2,
                        count=1,
                        dtype="uint8",
                        crs=CRS,
                        transform=TRANSFORM_20M,
                        nodata=0,
                    ) as output:
                        output.write(np.full((2, 2), 8, dtype=np.uint8), 1)
                    asset = asset.__class__(
                        observation=asset.observation,
                        band=asset.band,
                        retrieved_at=asset.retrieved_at,
                        path=path,
                        sha256=_sha256(path),
                        byte_size=path.stat().st_size,
                        crs=asset.crs,
                        width=2,
                        height=2,
                        transform=tuple(TRANSFORM_20M),
                        nodata=0,
                        scales=(1.0,),
                        offsets=(0.0,),
                    )
                all_cloud.append(asset)
            with self.assertRaises(SatelliteServiceError) as raised:
                SatelliteRasterProcessor().process(
                    pair=fixture.pair,
                    request=_request(),
                    assets=tuple(all_cloud),
                    output_path=Path(temporary) / "result.tif",
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(raised.exception.error.code, "SATELLITE.NO_VALID_PIXELS")
            self.assertFalse((Path(temporary) / "result.tif").exists())

    def test_modified_input_is_rejected_by_sha256_before_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fixture = SyntheticRasterFixture(Path(temporary) / "inputs")
            modified_path = fixture.assets[0].path
            modified_path.write_bytes(modified_path.read_bytes() + b"tampered")
            with self.assertRaises(SatelliteServiceError) as raised:
                SatelliteRasterProcessor().process(
                    pair=fixture.pair,
                    request=_request(),
                    assets=fixture.assets,
                    output_path=Path(temporary) / "result.tif",
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(raised.exception.error.code, "SATELLITE.INPUT_INTEGRITY_FAILED")

    def test_disallows_reflectance_grid_mismatch_without_explicit_reprojection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fixture = SyntheticRasterFixture(Path(temporary) / "inputs")
            changed_grid = []
            for asset in fixture.assets:
                if asset.band == "nir" and asset.observation == fixture.pair.later:
                    shifted = asset.path.with_name("shifted_nir.tif")
                    with rasterio.open(
                        shifted,
                        "w",
                        driver="GTiff",
                        width=4,
                        height=4,
                        count=1,
                        dtype="uint16",
                        crs=CRS,
                        transform=Affine.translation(500001, 40) @ Affine.scale(10, -10),
                        nodata=0,
                    ) as output:
                        output.write(np.full((4, 4), 7000, dtype=np.uint16), 1)
                    asset = RetrievedAsset(
                        observation=asset.observation,
                        band=asset.band,
                        retrieved_at=asset.retrieved_at,
                        path=shifted,
                        sha256=_sha256(shifted),
                        byte_size=shifted.stat().st_size,
                        crs=asset.crs,
                        width=4,
                        height=4,
                        transform=tuple(
                            Affine.translation(500001, 40) @ Affine.scale(10, -10)
                        ),
                        nodata=0,
                        scales=(1.0,),
                        offsets=(0.0,),
                    )
                changed_grid.append(asset)
            output_path = Path(temporary) / "result.tif"
            with self.assertRaises(SatelliteServiceError) as raised:
                SatelliteRasterProcessor().process(
                    pair=fixture.pair,
                    request=_request(),
                    assets=tuple(changed_grid),
                    output_path=output_path,
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(raised.exception.error.code, "SATELLITE.RASTER_GRID_MISMATCH")
            self.assertFalse(output_path.exists())

    def test_prevents_single_valid_pixel_and_reports_insufficient_coverage(self) -> None:
        with self.assertRaises(ValidationError):
            _request(minimum_valid_pixels=1)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pair = _pair()
            assets = []
            # 4x4 AOI: 16 pixels; mask 15 pixels via SCL=8 (cloud) leaving 1 valid pixel.
            scl_early = np.full((4, 4), 8, dtype=np.uint8)
            scl_early[0, 0] = 4
            arrays = {
                ("early", "red"): np.full((4, 4), 4000, dtype=np.uint16),
                ("early", "nir"): np.full((4, 4), 6000, dtype=np.uint16),
                ("early", "scl"): scl_early,
                ("late", "red"): np.full((4, 4), 3000, dtype=np.uint16),
                ("late", "nir"): np.full((4, 4), 7000, dtype=np.uint16),
                ("late", "scl"): np.full((4, 4), 4, dtype=np.uint8),
            }
            obs_map = {"early": pair.earlier, "late": pair.later}
            for (period, band), array in arrays.items():
                path = root / f"{period}_{band}.tif"
                with rasterio.open(
                    path,
                    "w",
                    driver="GTiff",
                    width=4,
                    height=4,
                    count=1,
                    dtype=array.dtype,
                    crs=CRS,
                    transform=TRANSFORM_10M,
                    nodata=0,
                ) as out:
                    out.write(array, 1)
                assets.append(
                    RetrievedAsset(
                        observation=obs_map[period],
                        band=band,
                        retrieved_at=NOW,
                        path=path,
                        sha256=_sha256(path),
                        byte_size=path.stat().st_size,
                        crs=CRS,
                        width=4,
                        height=4,
                        transform=tuple(TRANSFORM_10M),
                        nodata=0,
                        scales=(1.0,),
                        offsets=(0.0,),
                    )
                )

            output_path = root / "single_pixel.tif"
            with self.assertRaises(SatelliteServiceError) as single_pixel:
                SatelliteRasterProcessor().process(
                    pair=pair,
                    request=_request(minimum_valid_pixels=2, minimum_valid_pixel_fraction=0.05),
                    assets=tuple(assets),
                    output_path=output_path,
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(single_pixel.exception.error.code, "SATELLITE.INSUFFICIENT_VALID_PIXELS")
            self.assertEqual(single_pixel.exception.error.details["valid_pixels"], 1)
            self.assertFalse(output_path.exists())

            # 6 valid of 16 AOI pixels = 0.375 < minimum_valid_pixel_fraction=0.5
            scl_early_six = np.full((4, 4), 8, dtype=np.uint8)
            scl_early_six[0, :4] = 4
            scl_early_six[1, :2] = 4
            path_six = root / "early_scl.tif"
            with rasterio.open(
                path_six,
                "w",
                driver="GTiff",
                width=4,
                height=4,
                count=1,
                dtype="uint8",
                crs=CRS,
                transform=TRANSFORM_10M,
                nodata=0,
            ) as out:
                out.write(scl_early_six, 1)
            updated_assets = []
            for asset in assets:
                if asset.observation == pair.earlier and asset.band == "scl":
                    asset = RetrievedAsset(
                        observation=asset.observation,
                        band="scl",
                        retrieved_at=NOW,
                        path=path_six,
                        sha256=_sha256(path_six),
                        byte_size=path_six.stat().st_size,
                        crs=CRS,
                        width=4,
                        height=4,
                        transform=tuple(TRANSFORM_10M),
                        nodata=0,
                        scales=(1.0,),
                        offsets=(0.0,),
                    )
                updated_assets.append(asset)
            with self.assertRaises(SatelliteServiceError) as low_cov:
                SatelliteRasterProcessor().process(
                    pair=pair,
                    request=_request(minimum_valid_pixels=2, minimum_valid_pixel_fraction=0.5),
                    assets=tuple(updated_assets),
                    output_path=output_path,
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(
                low_cov.exception.error.code,
                "SATELLITE.VALID_PIXEL_COVERAGE_BELOW_MINIMUM",
            )
            self.assertEqual(low_cov.exception.error.details["valid_pixels"], 6)
            self.assertEqual(low_cov.exception.error.details["aoi_pixels"], 16)
            self.assertAlmostEqual(low_cov.exception.error.details["valid_pixel_fraction"], 0.375)
            self.assertFalse(output_path.exists())

    def test_hand_verifiable_reflectance_ndvi_masks_scale_offset_and_alignment(self) -> None:
        """Independently verify reflectance, NDVI, masks, alignment, counts, and area."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pair = _pair()
            obs_map = {"early": pair.earlier, "late": pair.later}
            # 3x4 = 12 AOI pixels (10m x 10m -> 100 m^2 each).
            aoi = AreaOfInterest(
                geometry_type="BoundingBox",
                coordinates=[500000.0, 10.0, 500040.0, 40.0],
                coordinate_reference_system=CRS,
            )
            scale = 0.0001
            offset = 0.0
            # Early raw float32 values with scale=0.0001, offset=0.0, nodata=-9999.0
            early_red = np.array(
                [
                    [2000.0, 2000.0, 1000.0, -9999.0],
                    [2000.0, float("nan"), float("inf"), 1000.0],
                    [2000.0, 2000.0, 2000.0, 0.0],
                ],
                dtype=np.float32,
            )
            early_nir = np.array(
                [
                    [6000.0, 6000.0, 3000.0, 5000.0],
                    [6000.0, 5000.0, 5000.0, 3000.0],
                    [6000.0, 6000.0, 6000.0, 0.0],
                ],
                dtype=np.float32,
            )
            # Late shifted by +10m x/+10m y? Keep shifted grid on late_nir with allow_reprojection=True
            # using exact integer alignment (offset by 10m with extra border so bilinear hits exact values).
            late_red = np.array(
                [
                    [4000.0, 2500.0, 1000.0, 2000.0],
                    [4000.0, 2000.0, 2000.0, 1000.0],
                    [2000.0, 2000.0, 2000.0, 2000.0],
                ],
                dtype=np.float32,
            )
            late_nir = np.array(
                [
                    [4000.0, 6500.0, 3000.0, 6000.0],
                    [4000.0, 6000.0, 6000.0, 3000.0],
                    [6000.0, 6000.0, 6000.0, 6000.0],
                ],
                dtype=np.float32,
            )
            # SCL classes:
            # (0,0)=4 valid (changed: early NDVI=0.5, late NDVI=0.0, diff=0.5 >= 0.2 -> 1)
            # (0,1)=5 valid (unchanged: early NDVI=0.5, late NDVI=(0.65-0.25)/0.9=0.4444, diff=0.0556 < 0.2 -> 0)
            # (0,2)=6 valid (unchanged: early NDVI=0.5, late NDVI=0.5, diff=0.0 -> 0)
            # (0,3)=4 -> NoData in early_red -> excluded (255)
            # (1,0)=4 valid (changed: early NDVI=0.5, late NDVI=0.0, diff=0.5 >= 0.2 -> 1)
            # (1,1)=4 -> NaN in early_red -> excluded (255)
            # (1,2)=4 -> Inf in early_red -> excluded (255)
            # (1,3)=3 (cloud shadow!) -> cloud_masked -> excluded (255)
            # (2,0)=8 (cloud!) -> cloud_masked -> excluded (255)
            # (2,1)=10 (cirrus!) -> cloud_masked -> excluded (255)
            # (2,2)=4 valid (unchanged: early NDVI=0.5, late NDVI=0.5 -> 0)
            # (2,3)=4 -> zero denominator (0 + 0 = 0) -> excluded (255)
            early_scl = np.array(
                [
                    [4, 5, 6, 4],
                    [4, 4, 4, 3],
                    [8, 10, 4, 4],
                ],
                dtype=np.uint8,
            )
            late_scl = np.full((3, 4), 4, dtype=np.uint8)

            # Recompute hand expectations explicitly from reflectance formula:
            expected_valid_pixels = 5  # (0,0), (0,1), (0,2), (1,0), (2,2)
            expected_changed_pixels = 2  # (0,0), (1,0)
            expected_cloud_masked_pixels = 3  # (1,3)=3, (2,0)=8, (2,1)=10
            expected_excluded_pixels = 12 - 5
            expected_area_m2 = 2 * 100.0
            expected_percent = 2 / 5 * 100.0

            # Also test allow_reprojection=True by storing late_nir on a 4x5 grid offset by 10m
            # where interior pixels align cleanly. Actually let's use exact same extent/resolution
            # in an expanded 5x6 grid so bilinear reprojection samples exact cell centers.
            late_nir_padded = np.full((5, 6), 6000.0, dtype=np.float32)
            late_nir_padded[1:4, 1:5] = late_nir
            transform_padded = from_origin(499990, 50, 10, 10)

            specs = [
                ("early", "red", early_red, TRANSFORM_10M, -9999.0, scale, offset),
                ("early", "nir", early_nir, TRANSFORM_10M, -9999.0, scale, offset),
                ("early", "scl", early_scl, TRANSFORM_10M, 0, 1.0, 0.0),
                ("late", "red", late_red, TRANSFORM_10M, -9999.0, scale, offset),
                ("late", "nir", late_nir_padded, transform_padded, -9999.0, scale, offset),
                ("late", "scl", late_scl, TRANSFORM_10M, 0, 1.0, 0.0),
            ]
            assets = []
            for period, band, arr, tr, nd, sc, off in specs:
                path = root / f"{period}_{band}.tif"
                with rasterio.open(
                    path,
                    "w",
                    driver="GTiff",
                    width=arr.shape[1],
                    height=arr.shape[0],
                    count=1,
                    dtype=arr.dtype,
                    crs=CRS,
                    transform=tr,
                    nodata=nd,
                ) as out:
                    out.write(arr, 1)
                    out.scales = (sc,)
                    out.offsets = (off,)
                assets.append(
                    RetrievedAsset(
                        observation=obs_map[period],
                        band=band,
                        retrieved_at=NOW,
                        path=path,
                        sha256=_sha256(path),
                        byte_size=path.stat().st_size,
                        crs=CRS,
                        width=arr.shape[1],
                        height=arr.shape[0],
                        transform=tuple(tr),
                        nodata=nd,
                        scales=(sc,),
                        offsets=(off,),
                    )
                )

            output_path = root / "hand_verified.tif"
            result = SatelliteRasterProcessor().process(
                pair=pair,
                request=_request(
                    area_of_interest=aoi,
                    ndvi_change_threshold=0.2,
                    minimum_valid_pixels=2,
                    minimum_valid_pixel_fraction=0.4,
                    allow_reprojection=True,
                ),
                assets=tuple(assets),
                output_path=output_path,
                runtime_version="3.10.11",
                data_designation=DataDesignation.SYNTHETIC,
            )

            self.assertEqual(result.total_pixels, 12)
            self.assertEqual(result.aoi_pixels, 12)
            self.assertEqual(result.valid_pixels, expected_valid_pixels)
            self.assertEqual(result.excluded_pixels, expected_excluded_pixels)
            self.assertEqual(result.cloud_masked_pixels, expected_cloud_masked_pixels)
            self.assertEqual(result.potentially_changed_pixels, expected_changed_pixels)
            self.assertAlmostEqual(result.valid_pixel_fraction, 5 / 12)
            self.assertAlmostEqual(result.potential_change_area_m2, expected_area_m2)
            self.assertAlmostEqual(result.percent_valid_area_affected, expected_percent)

            with rasterio.open(output_path) as out_ds:
                written = out_ds.read(1)
            expected_raster = np.array(
                [
                    [1, 0, 0, 255],
                    [1, 255, 255, 255],
                    [255, 255, 0, 255],
                ],
                dtype=np.uint8,
            )
            np.testing.assert_array_equal(written, expected_raster)
            self.assertTrue(
                any("does not establish deforestation" in item for item in result.limitations)
            )

    def test_rejects_radar_modality_and_is_reproducible_across_runs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "inputs")
            first_out = root / "run1.tif"
            second_out = root / "run2.tif"
            processor = SatelliteRasterProcessor()
            first = processor.process(
                pair=fixture.pair,
                request=_request(),
                assets=fixture.assets,
                output_path=first_out,
                runtime_version="3.10.11",
                data_designation=DataDesignation.SYNTHETIC,
            )
            second = processor.process(
                pair=fixture.pair,
                request=_request(),
                assets=fixture.assets,
                output_path=second_out,
                runtime_version="3.10.11",
                data_designation=DataDesignation.SYNTHETIC,
            )
            self.assertEqual(first.valid_pixels, second.valid_pixels)
            self.assertEqual(first.potentially_changed_pixels, second.potentially_changed_pixels)
            self.assertEqual(first.potential_change_area_m2, second.potential_change_area_m2)
            self.assertEqual(first.processing_parameters, second.processing_parameters)
            with rasterio.open(first_out) as d1, rasterio.open(second_out) as d2:
                np.testing.assert_array_equal(d1.read(1), d2.read(1))

            radar_pair = SatelliteObservationPair(
                earlier=fixture.pair.earlier.model_copy(
                    update={"sensor_type": SensorModality.RADAR}
                ),
                later=fixture.pair.later,
                temporal_separation_days=fixture.pair.temporal_separation_days,
            )
            radar_assets = tuple(
                RetrievedAsset(
                    observation=(
                        radar_pair.earlier
                        if asset.observation == fixture.pair.earlier
                        else radar_pair.later
                    ),
                    band=asset.band,
                    retrieved_at=asset.retrieved_at,
                    path=asset.path,
                    sha256=asset.sha256,
                    byte_size=asset.byte_size,
                    crs=asset.crs,
                    width=asset.width,
                    height=asset.height,
                    transform=asset.transform,
                    nodata=asset.nodata,
                    scales=asset.scales,
                    offsets=asset.offsets,
                )
                for asset in fixture.assets
            )
            with self.assertRaises(SatelliteServiceError) as raised:
                processor.process(
                    pair=radar_pair,
                    request=_request(),
                    assets=radar_assets,
                    output_path=root / "radar.tif",
                    runtime_version="3.10.11",
                    data_designation=DataDesignation.SYNTHETIC,
                )
            self.assertEqual(
                raised.exception.error.code,
                "SATELLITE.SENSOR_MODALITY_UNSUPPORTED",
            )


class SatelliteExecutionServiceTests(unittest.TestCase):
    def test_unknown_investigation_fails_before_catalogue_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with EarthTraceFoundation(Path(temporary) / "ledger.sqlite3") as foundation:
                service = SatelliteExecutionService(
                    foundation.ledger,
                    data_directory=Path(temporary) / "runs",
                    provider_factory=lambda: self.fail(
                        "catalogue provider must not be constructed"
                    ),
                )
                with self.assertRaises(SatelliteServiceError) as raised:
                    service.execute(_request())
                self.assertEqual(
                    raised.exception.error.code,
                    "SATELLITE.INVESTIGATION_NOT_FOUND",
                )

    def test_full_offline_execution_persists_unverified_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "synthetic")
            request = _request()
            with EarthTraceFoundation(root / "ledger.sqlite3") as foundation:
                investigation = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Synthetic satellite test",
                            description="Offline service integration using synthetic rasters.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="test",
                    )
                )
                request = request.model_copy(
                    update={"investigation_id": investigation.investigation_id}
                )

                class FakeProvider:
                    def search(self, _request):
                        return (fixture.pair.earlier, fixture.pair.later)

                    def close(self):
                        return None

                class FakeRetriever:
                    def __init__(self, *, data_directory, **_kwargs):
                        self.data_directory = Path(data_directory)
                        self.assets = {
                            (str(asset.observation.observation_id), asset.band): asset
                            for asset in fixture.assets
                        }

                    def retrieve(self, observation, band, _request, *, run_id):
                        asset = self.assets[(str(observation.observation_id), band)]
                        target = (
                            self.data_directory
                            / run_id
                            / str(observation.observation_id)
                            / f"{band}.tif"
                        )
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(asset.path, target)
                        return RetrievedAsset(
                            observation=asset.observation,
                            band=asset.band,
                            retrieved_at=asset.retrieved_at,
                            path=target,
                            sha256=asset.sha256,
                            byte_size=target.stat().st_size,
                            crs=asset.crs,
                            width=asset.width,
                            height=asset.height,
                            transform=asset.transform,
                            nodata=asset.nodata,
                            scales=asset.scales,
                            offsets=asset.offsets,
                        )

                    def close(self):
                        return None

                service = SatelliteExecutionService(
                    foundation.ledger,
                    data_directory=root / "runs",
                    provider_factory=FakeProvider,
                    retriever_factory=FakeRetriever,
                    data_designation=DataDesignation.SYNTHETIC,
                )
                execution = service.execute(request)
                self.assertEqual(execution.status.value, "SUCCEEDED")
                self.assertGreaterEqual(execution.duration_seconds, 0.0)
                self.assertEqual(execution.analysis.data_designation.value, "SYNTHETIC")
                records = foundation.ledger.list_for_investigation(
                    investigation.investigation_id
                )
                self.assertEqual(len(records), 3)
                self.assertEqual(
                    [record.evidence_type for record in records],
                    [EvidenceType.OBS, EvidenceType.OBS, EvidenceType.CALC],
                )
                self.assertTrue(
                    all(record.verification_status.value == "UNVERIFIED" for record in records)
                )
                calculation = records[-1]
                self.assertEqual(len(calculation.related_evidence_ids), 2)
                self.assertEqual(
                    calculation.method_and_parameters["workload_provenance"][
                        "workload"
                    ]["data_designation"],
                    "SYNTHETIC",
                )
                self.assertIn("selection_reasons", calculation.method_and_parameters)
                self.assertIn("selection_limitations", calculation.method_and_parameters)
                # Verify satellite spectral change alone cannot confirm deforestation.
                deforestation_report = foundation.validator.validate(
                    ValidationRequest(
                        investigation_id=investigation.investigation_id,
                        claims=(
                            MaterialClaim(
                                investigation_id=investigation.investigation_id,
                                statement="NDVI change proves deforestation occurred.",
                                claim_type=ClaimType.DEFORESTATION_CONFIRMATION,
                                evidence_ids=(calculation.evidence_id,),
                            ),
                        ),
                    )
                )
                self.assertEqual(deforestation_report.status, ValidationStatus.FAILED)
                self.assertIn(
                    "POLICY.INDEPENDENT_CONFIRMATION_REQUIRED",
                    {item.code for item in deforestation_report.findings},
                )


if __name__ == "__main__":
    unittest.main()
