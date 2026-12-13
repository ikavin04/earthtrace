"""Agent 2 — Satellite Intelligence Agent."""

from contextlib import ExitStack
from datetime import datetime, timezone
from uuid import UUID

from satellite.aoi import validate_aoi
from satellite.errors import SatelliteServiceError
from satellite.selection import select_observation_pair
from services.provenance import (
    build_observation_provenance_payload,
    validate_real_observation_authenticity,
)
from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    DataDesignation,
    EvidenceRecord,
    EvidenceType,
    EvidenceVerificationStatus,
    RetrievedAssetSummary,
    SatelliteIntelligenceInput,
    SatelliteIntelligenceOutput,
    SatelliteObservation,
    SensorModality,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


def run_satellite_intelligence(
    agent_input: SatelliteIntelligenceInput,
    context: AgentExecutionContext,
) -> SatelliteIntelligenceOutput:
    """Validate AOI, discover observations, retrieve verified raster assets, and record OBS/MISSING."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(AgentResponsibility.SATELLITE_INTELLIGENCE)
    request = agent_input.search_request
    investigation_id = request.investigation_id

    try:
        context.authorize_tool(
            role=AgentResponsibility.SATELLITE_INTELLIGENCE,
            tool_name="aoi.validate",
            investigation_id=investigation_id,
        )
        _, area_km2 = validate_aoi(
            request.area_of_interest,
            maximum_area_km2=request.maximum_aoi_area_km2,
            investigation_id=investigation_id,
        )

        with ExitStack() as stack:
            provider = context.provider_factory()
            stack.callback(provider.close)
            retriever = context.retriever_factory(
                data_directory=context.data_directory,
                data_designation=agent_input.data_designation,
            )
            stack.callback(retriever.close)

            observations: tuple[SatelliteObservation, ...] = context.run_reliable_tool(
                role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                tool_name="satellite.discover",
                investigation_id=investigation_id,
                provider_name="earth_search_stac",
                operation=lambda: provider.search(request),
            )
            pair = select_observation_pair(observations, request)
            modalities = tuple(
                dict.fromkeys((pair.earlier.sensor_type, pair.later.sensor_type))
            )

            has_paired_scl = all(
                "scl" in obs.assets for obs in (pair.earlier, pair.later)
            )
            if request.require_cloud_mask and not has_paired_scl:
                raise SatelliteServiceError(
                    "SATELLITE.CLOUD_MASK_REQUIRED",
                    "No paired Scene Classification Layer assets are available.",
                    investigation_id=investigation_id,
                )
            bands = ("red", "nir", "scl") if has_paired_scl else ("red", "nir")

            retrieved_summaries: list[RetrievedAssetSummary] = []
            observation_records: list[EvidenceRecord] = []
            for obs in (pair.earlier, pair.later):
                obs_assets = []
                for band in bands:
                    retrieved = context.run_reliable_tool(
                        role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                        tool_name="satellite.retrieve",
                        investigation_id=investigation_id,
                        provider_name="earth_search_cog",
                        operation=lambda o=obs, b=band: retriever.retrieve(
                            o,
                            b,
                            request,
                            run_id=str(agent_input.run_id),
                        ),
                    )
                    obs_assets.append(retrieved)
                    retrieved_summaries.append(
                        RetrievedAssetSummary(
                            observation_id=obs.observation_id,
                            product_id=obs.product_id,
                            band=retrieved.band,
                            sensor_type=obs.sensor_type,
                            path=str(retrieved.path),
                            sha256=retrieved.sha256,
                            byte_size=retrieved.byte_size,
                            crs=retrieved.crs,
                            width=retrieved.width,
                            height=retrieved.height,
                            transform=retrieved.transform,
                            nodata=retrieved.nodata,
                            scales=retrieved.scales,
                            offsets=retrieved.offsets,
                            retrieved_at=retrieved.retrieved_at,
                        )
                    )
                if agent_input.data_designation == DataDesignation.REAL:
                    authentic, auth_reason = validate_real_observation_authenticity(obs, obs_assets)
                    if not authentic:
                        raise SatelliteServiceError(
                            "SATELLITE.PROVENANCE_INVALID",
                            auth_reason,
                            investigation_id=investigation_id,
                        )
                prov_payload = build_observation_provenance_payload(
                    obs,
                    obs_assets,
                    data_designation=agent_input.data_designation,
                )
                red_asset = next(a for a in obs_assets if a.band == "red")
                observation_records.append(
                    EvidenceRecord(
                        investigation_id=investigation_id,
                        evidence_type=EvidenceType.OBS,
                        provenance=SourceProvenance(
                            source=obs.provider,
                            source_url=obs.assets["red"].href,
                            retrieval_timestamp=red_asset.retrieved_at,
                            relevant_observation_date=obs.acquired_at,
                        ),
                        observation_or_exact_text=(
                            f"Retrieved {obs.sensor_type.value} observation {obs.product_id} "
                            f"acquired {obs.acquired_at.isoformat()} for AOI ({area_km2:.4f} km^2)."
                        ),
                        method_and_parameters={
                            "data_designation": agent_input.data_designation.value,
                            "collection": obs.collection,
                            "sensor_type": obs.sensor_type.value,
                            "cloud_cover_percent": obs.cloud_cover_percent,
                            "scene_cloud_cover_note": (
                                "Catalogue whole-scene cloud cover; AOI valid-pixel coverage is evaluated during raster processing."
                            ),
                            "bands_retrieved": list(bands),
                            "sha256_by_band": {a.band: a.sha256 for a in obs_assets},
                            "stac_provenance": prov_payload,
                        },
                        structured_result={
                            "data_designation": agent_input.data_designation.value,
                            "provider": obs.provider,
                            "collection": obs.collection,
                            "product_id": obs.product_id,
                            "sensor_type": obs.sensor_type.value,
                            "acquired_at": obs.acquired_at.isoformat(),
                            "cloud_cover_percent": obs.cloud_cover_percent,
                            "retrieved_bands": list(bands),
                            "stac_provenance": {
                                k: v
                                for k, v in prov_payload.items()
                                if k in {"stac_endpoint", "stac_item_id", "stac_collection", "stac_datetime", "stac_asset_hrefs"}
                            },
                            "retrieved_assets": prov_payload["retrieved_assets"],
                        },
                        verification_status=EvidenceVerificationStatus.UNVERIFIED,
                    )
                )

        persisted_obs = context.ledger.append_bundle(tuple(observation_records))
        obs_ids = tuple(record.evidence_id for record in persisted_obs)
        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.SATELLITE_INTELLIGENCE.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            evidence_ids=obs_ids,
            details={
                "earlier_product": pair.earlier.product_id,
                "later_product": pair.later.product_id,
                "modalities": [m.value for m in modalities],
                "retrieved_asset_count": len(retrieved_summaries),
            },
        )
        finding = StructuredFinding(
            finding=(
                f"Retrieved {len(retrieved_summaries)} verified raster assets for pair "
                f"{pair.earlier.product_id} and {pair.later.product_id} ({area_km2:.4f} km^2 AOI)."
            ),
            evidence_ids=obs_ids,
            uncertainty=(
                "Scene-level cloud cover does not guarantee AOI pixel clarity until pixel-level masking."
            ),
            limitations=pair.limitations,
            structured_details={
                "earlier_product_id": pair.earlier.product_id,
                "later_product_id": pair.later.product_id,
                "temporal_separation_days": pair.temporal_separation_days,
                "sensor_modalities": [m.value for m in modalities],
            },
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=obs_ids,
            uncertainty=finding.uncertainty,
            limitations=pair.limitations,
            execution=build_execution_metadata(started_at),
        )
        return SatelliteIntelligenceOutput(
            investigation_id=investigation_id,
            selected_pair=pair,
            retrieved_assets=tuple(retrieved_summaries),
            sensor_modalities=modalities,
            observation_evidence_ids=obs_ids,
            envelope=envelope,
        )
    except Exception as exc:
        # Record explicit MISSING evidence when satellite observations could not be retrieved.
        missing_record = EvidenceRecord(
            investigation_id=investigation_id,
            evidence_type=EvidenceType.MISSING,
            provenance=SourceProvenance(
                source="EarthTrace Satellite Intelligence Agent",
                source_file_reference=f"satellite-search:{agent_input.run_id}",
                retrieval_timestamp=datetime.now(timezone.utc),
            ),
            observation_or_exact_text=(
                f"Satellite observations or assets unavailable: {exc}"
            ),
            method_and_parameters={
                "data_designation": agent_input.data_designation.value,
                "require_cloud_mask": request.require_cloud_mask,
            },
            structured_result={"error_message": str(exc)},
            verification_status=EvidenceVerificationStatus.MISSING,
        )
        persisted_missing = context.ledger.append(missing_record)
        agent_error = error_from_exception(
            exc, component=AgentResponsibility.SATELLITE_INTELLIGENCE.value
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            evidence_ids=(persisted_missing.evidence_id,),
            limitations=(
                "Satellite imagery could not be retrieved and validated; no retrieval was fabricated.",
            ),
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return SatelliteIntelligenceOutput(
            investigation_id=investigation_id,
            missing_evidence_ids=(persisted_missing.evidence_id,),
            available_without_retrieval=False,
            envelope=envelope,
        )
