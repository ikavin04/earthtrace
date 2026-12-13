"""Orchestrates public Sentinel-2 discovery, retrieval, processing, and evidence storage."""

from datetime import datetime, timezone
from contextlib import ExitStack
from collections.abc import Callable
import logging
import platform
import sys
from pathlib import Path
import time
from uuid import UUID, uuid4, uuid5

from rasterio.crs import CRS

from evidence.ledger import EvidenceLedger
from services.provenance import (
    build_observation_provenance_payload,
    validate_real_observation_authenticity,
)
from shared.contracts import (
    DataDesignation,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    ExecutionEnvironment,
    RasterMetadata,
    SatelliteExecutionResult,
    SatelliteExecutionStatus,
    SatelliteAnalysisResult,
    SatelliteObservation,
    SatelliteObservationPair,
    SatelliteSearchRequest,
    SourceProvenance,
    WorkloadIdentity,
    WorkloadInputMetadata,
    WorkloadOutputMetadata,
    WorkloadProvenance,
)

from .aoi import validate_aoi
from .errors import SatelliteServiceError
from .processing import SatelliteRasterProcessor
from .provider import EarthSearchProvider
from .retrieval import CogAssetRetriever, RetrievedAsset
from .selection import select_observation_pair


_LOGGER = logging.getLogger(__name__)
_WORKLOAD_NAME = "sentinel2-ndvi-change"
_WORKLOAD_VERSION = "1"


class SatelliteExecutionService:
    """Runs deterministic local processing and appends its provenance to the ledger."""

    def __init__(
        self,
        ledger: EvidenceLedger,
        *,
        data_directory: str | Path | None = None,
        provider_factory: Callable[[], EarthSearchProvider] = EarthSearchProvider,
        retriever_factory: Callable[..., CogAssetRetriever] = CogAssetRetriever,
        processor: SatelliteRasterProcessor | None = None,
        data_designation: DataDesignation = DataDesignation.REAL,
    ) -> None:
        if not isinstance(data_designation, DataDesignation):
            raise ValueError("data_designation must be an explicit DataDesignation value.")
        self._ledger = ledger
        self._data_directory = Path(
            data_directory
            or Path(__file__).resolve().parents[1] / "data" / "satellite"
        ).resolve()
        self._provider_factory = provider_factory
        self._retriever_factory = retriever_factory
        self._processor = processor or SatelliteRasterProcessor()
        self._data_designation = data_designation

    def execute(self, request: SatelliteSearchRequest) -> SatelliteExecutionResult:
        started = time.monotonic()
        run_id = uuid4()
        completed = False
        failure_code = "SATELLITE.UNEXPECTED_FAILURE"
        selected_provider = "Earth Search by Element84"
        try:
            if not self._ledger.investigation_exists(request.investigation_id):
                raise SatelliteServiceError(
                    "SATELLITE.INVESTIGATION_NOT_FOUND",
                    "Satellite processing requires an existing investigation.",
                    investigation_id=request.investigation_id,
                )
            validate_aoi(
                request.area_of_interest,
                maximum_area_km2=request.maximum_aoi_area_km2,
                investigation_id=request.investigation_id,
            )
            with ExitStack() as stack:
                provider = self._provider_factory()
                stack.callback(provider.close)
                retriever = self._retriever_factory(
                    data_directory=self._data_directory,
                    data_designation=self._data_designation,
                )
                stack.callback(retriever.close)
                observations = provider.search(request)
                pair = select_observation_pair(observations, request)
                selected_provider = pair.earlier.provider
                assets = self._retrieve_assets(pair, request, retriever, str(run_id))
                if self._data_designation == DataDesignation.REAL:
                    for obs in (pair.earlier, pair.later):
                        obs_assets = tuple(
                            a for a in assets if a.observation.observation_id == obs.observation_id
                        )
                        authentic, auth_reason = validate_real_observation_authenticity(obs, obs_assets)
                        if not authentic:
                            raise SatelliteServiceError(
                                "SATELLITE.PROVENANCE_INVALID",
                                auth_reason,
                                investigation_id=request.investigation_id,
                            )
                output_path = self._data_directory / str(run_id) / "changed_pixels.tif"
                analysis = self._processor.process(
                    pair=pair,
                    request=request,
                    assets=assets,
                    output_path=output_path,
                    runtime_version=sys.version.split()[0],
                    data_designation=self._data_designation,
                )
                provenance = _build_workload_provenance(
                    run_id=run_id,
                    data_directory=self._data_directory,
                    pair=pair,
                    request=request,
                    inputs=assets,
                    output_path=output_path,
                    analysis=analysis,
                    runtime_version=sys.version.split()[0],
                    data_designation=self._data_designation,
                )
                evidence_ids = self._append_evidence(
                    pair=pair,
                    request=request,
                    assets=assets,
                    output_path=output_path,
                    analysis=analysis,
                    provenance=provenance,
                    run_id=run_id,
                )
                duration_seconds = time.monotonic() - started
                result = SatelliteExecutionResult(
                    run_id=run_id,
                    status=SatelliteExecutionStatus.SUCCEEDED,
                    duration_seconds=duration_seconds,
                    analysis=analysis,
                    workload_provenance=provenance.model_dump(mode="json"),
                    evidence_ids=evidence_ids,
                    completed_at=datetime.now(timezone.utc),
                )
            duration_seconds = time.monotonic() - started
            completed = True
            return result
        except SatelliteServiceError as exc:
            failure_code = exc.error.code
            raise
        finally:
            duration_seconds = time.monotonic() - started
            status = "SUCCEEDED" if completed else "FAILED"
            _LOGGER.info(
                "Satellite execution run_id=%s investigation_id=%s provider=%s "
                "status=%s duration_seconds=%.6f error_code=%s",
                run_id,
                request.investigation_id,
                selected_provider,
                status,
                duration_seconds,
                "" if completed else failure_code,
            )

    @staticmethod
    def _retrieve_assets(
        pair: SatelliteObservationPair,
        request: SatelliteSearchRequest,
        retriever: CogAssetRetriever,
        run_id: str,
    ) -> tuple[RetrievedAsset, ...]:
        observations = (pair.earlier, pair.later)
        has_paired_scl = all("scl" in observation.assets for observation in observations)
        bands = ("red", "nir", "scl") if has_paired_scl else ("red", "nir")
        if request.require_cloud_mask and not has_paired_scl:
            raise SatelliteServiceError(
                "SATELLITE.CLOUD_MASK_REQUIRED",
                "No paired Scene Classification Layer assets are available.",
                investigation_id=request.investigation_id,
            )
        retrieved = []
        for observation in observations:
            for band in bands:
                retrieved.append(
                    retriever.retrieve(
                        observation,
                        band,
                        request,
                        run_id=run_id,
                    )
                )
        return tuple(retrieved)

    def _append_evidence(
        self,
        *,
        pair: SatelliteObservationPair,
        request: SatelliteSearchRequest,
        assets: tuple[RetrievedAsset, ...],
        output_path: Path,
        analysis: SatelliteAnalysisResult,
        provenance: WorkloadProvenance,
        run_id: UUID,
    ) -> tuple[UUID, ...]:
        observation_records = tuple(
            _observation_evidence(
                observation,
                request.investigation_id,
                next(
                    asset.retrieved_at
                    for asset in assets
                    if asset.observation.observation_id == observation.observation_id
                    and asset.band == "red"
                ),
                obs_assets=tuple(
                    asset for asset in assets if asset.observation.observation_id == observation.observation_id
                ),
                data_designation=self._data_designation,
            )
            for observation in (pair.earlier, pair.later)
        )

        output_reference = str(output_path.relative_to(self._data_directory))
        calculation = EvidenceRecord(
            investigation_id=request.investigation_id,
            evidence_type=EvidenceType.CALC,
            provenance=SourceProvenance(
                source="EarthTrace deterministic Sentinel-2 raster processing",
                source_file_reference=output_reference,
                retrieval_timestamp=datetime.now(timezone.utc),
                relevant_observation_date=pair.later.acquired_at,
            ),
            observation_or_exact_text=(
                "Potential spectral change calculated from a thresholded difference "
                "between two Sentinel-2 NDVI rasters; this does not establish cause or deforestation."
            ),
            method_and_parameters={
                "method": analysis.method,
                "processing_parameters": analysis.processing_parameters,
                "selection_metrics": pair.selection_metrics,
                "selection_reasons": list(pair.selection_reasons),
                "selection_limitations": list(pair.limitations),
                "workload_provenance": provenance.model_dump(mode="json"),
                "run_id": str(run_id),
            },
            structured_result=analysis.model_dump(mode="json"),
            verification_status=EvidenceVerificationStatus.UNVERIFIED,
            related_evidence_ids=tuple(record.evidence_id for record in observation_records),
            relationships=tuple(
                EvidenceRelationship(
                    related_evidence_id=record.evidence_id,
                    relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                )
                for record in observation_records
            ),
        )
        persisted = self._ledger.append_bundle((*observation_records, calculation))
        return tuple(record.evidence_id for record in persisted)


def _observation_evidence(
    observation: SatelliteObservation,
    investigation_id: UUID,
    retrieved_at: datetime,
    *,
    obs_assets: tuple[RetrievedAsset, ...] = (),
    data_designation: DataDesignation = DataDesignation.SYNTHETIC,
) -> EvidenceRecord:
    prov_payload = build_observation_provenance_payload(
        observation,
        obs_assets,
        data_designation=data_designation,
    )
    return EvidenceRecord(
        investigation_id=investigation_id,
        evidence_type=EvidenceType.OBS,
        provenance=SourceProvenance(
            source=observation.provider,
            source_url=observation.assets["red"].href,
            retrieval_timestamp=retrieved_at,
            relevant_observation_date=observation.acquired_at,
        ),
        observation_or_exact_text=(
            f"Sentinel-2 product {observation.product_id} acquired "
            f"{observation.acquired_at.isoformat()}."
        ),
        method_and_parameters={
            "data_designation": data_designation.value,
            "collection": observation.collection,
            "cloud_cover_percent": observation.cloud_cover_percent,
            "scene_cloud_cover_note": (
                "Catalogue whole-scene cloud cover; does not guarantee AOI-level valid-pixel coverage."
            ),
            "spatial_resolution_m": observation.spatial_resolution_m,
            "processing_baseline": observation.processing_baseline,
            "product_version": observation.product_version,
            "stac_provenance": prov_payload,
        },
        structured_result={
            "data_designation": data_designation.value,
            "provider": observation.provider,
            "collection": observation.collection,
            "product_id": observation.product_id,
            "acquired_at": observation.acquired_at.isoformat(),
            "cloud_cover_percent": observation.cloud_cover_percent,
            "bbox": list(observation.bbox) if observation.bbox else None,
            "assets": {
                band: str(asset.href) for band, asset in observation.assets.items()
            },
            "stac_provenance": {
                k: v
                for k, v in prov_payload.items()
                if k in {"stac_endpoint", "stac_item_id", "stac_collection", "stac_datetime", "stac_asset_hrefs"}
            },
            "retrieved_assets": prov_payload["retrieved_assets"],
        },
        verification_status=EvidenceVerificationStatus.UNVERIFIED,
    )


def _build_workload_provenance(
    *,
    run_id: UUID,
    data_directory: Path,
    pair: SatelliteObservationPair,
    request: SatelliteSearchRequest,
    inputs: tuple[RetrievedAsset, ...],
    output_path: Path,
    analysis: SatelliteAnalysisResult,
    runtime_version: str,
    data_designation: DataDesignation,
) -> WorkloadProvenance:
    input_metadata = tuple(
        WorkloadInputMetadata(
            input_id=uuid5(asset.observation.observation_id, asset.band),
            file_name=_safe_relative_name(asset.path, data_directory),
            sha256=asset.sha256,
            byte_size=asset.byte_size,
            media_type="image/tiff; application=geotiff",
            raster=_raster_metadata(
                asset.crs,
                asset.width,
                asset.height,
                asset.transform,
            ),
        )
        for asset in inputs
    )
    output_metadata = WorkloadOutputMetadata(
        output_id=analysis.analysis_id,
        file_name=_safe_relative_name(output_path, data_directory),
        sha256=analysis.output_sha256,
        byte_size=output_path.stat().st_size,
        media_type="image/tiff; application=geotiff",
        raster=RasterMetadata(
            crs=analysis.raster.crs,
            width=analysis.raster.width,
            height=analysis.raster.height,
            resolution_x=analysis.raster.resolution_x_m,
            resolution_y=analysis.raster.resolution_y_m,
            resolution_units="metres",
        ),
    )
    return WorkloadProvenance(
        workload=WorkloadIdentity(
            workload_id=run_id,
            name=_WORKLOAD_NAME,
            version=_WORKLOAD_VERSION,
            data_designation=data_designation,
        ),
        source_identifier=(
            f"{pair.earlier.provider}:{pair.earlier.collection}:"
            f"{pair.earlier.product_id}|{pair.later.product_id}"
        ),
        acquisition_start=pair.earlier.acquired_at,
        acquisition_end=pair.later.acquired_at,
        inputs=input_metadata,
        outputs=(output_metadata,),
        processing_parameters={
            **analysis.processing_parameters,
            "investigation_id": str(request.investigation_id),
            "temporal_separation_days": pair.temporal_separation_days,
        },
        environment=ExecutionEnvironment(
            runtime="CPython",
            runtime_version=runtime_version,
            operating_system=platform.platform(),
            provider=pair.earlier.provider,
            dependency_versions=analysis.dependency_versions,
        ),
    )


def _safe_relative_name(path: Path, base_directory: Path) -> str:
    try:
        return str(path.resolve().relative_to(base_directory.resolve()))
    except ValueError:
        return path.name


def _raster_metadata(
    crs_text: str,
    width: int,
    height: int,
    transform: tuple[float, ...],
) -> RasterMetadata:
    crs = CRS.from_string(crs_text)
    units = crs.linear_units if crs.is_projected else "degrees"
    return RasterMetadata(
        crs=crs.to_string(),
        width=width,
        height=height,
        resolution_x=(
            (transform[0] ** 2 + transform[3] ** 2) ** 0.5
        ),
        resolution_y=(
            (transform[1] ** 2 + transform[4] ** 2) ** 0.5
        ),
        resolution_units=units,
    )
