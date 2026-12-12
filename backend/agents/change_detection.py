"""Agent 3 — Change Detection Agent."""

from datetime import datetime, timezone
from pathlib import Path
import platform
import sys

from satellite.processing import SatelliteRasterProcessor
from satellite.retrieval import RetrievedAsset
from satellite.service import _build_workload_provenance
from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    ChangeDetectionInput,
    ChangeDetectionOutput,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


def run_change_detection(
    agent_input: ChangeDetectionInput,
    context: AgentExecutionContext,
    *,
    processor: SatelliteRasterProcessor | None = None,
) -> ChangeDetectionOutput:
    """Invoke deterministic raster processing and persist CALC evidence linked to OBS."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(AgentResponsibility.CHANGE_DETECTION)
    investigation_id = agent_input.investigation_id
    raster_processor = processor or SatelliteRasterProcessor()

    try:
        obs_by_id = {
            agent_input.pair.earlier.observation_id: agent_input.pair.earlier,
            agent_input.pair.later.observation_id: agent_input.pair.later,
        }
        retrieved_assets = tuple(
            RetrievedAsset(
                observation=obs_by_id[summary.observation_id],
                band=summary.band,
                retrieved_at=summary.retrieved_at,
                path=Path(summary.path),
                sha256=summary.sha256,
                byte_size=summary.byte_size,
                crs=summary.crs,
                width=summary.width,
                height=summary.height,
                transform=summary.transform,
                nodata=summary.nodata,
                scales=summary.scales,
                offsets=summary.offsets,
            )
            for summary in agent_input.retrieved_assets
        )
        output_path = Path(agent_input.output_path)
        runtime_version = sys.version.split()[0]

        analysis = context.run_reliable_tool(
            role=AgentResponsibility.CHANGE_DETECTION,
            tool_name="geospatial.ndvi_diff",
            investigation_id=investigation_id,
            operation=lambda: raster_processor.process(
                pair=agent_input.pair,
                request=agent_input.search_request,
                assets=retrieved_assets,
                output_path=output_path,
                runtime_version=runtime_version,
                data_designation=agent_input.data_designation,
            ),
        )
        provenance = _build_workload_provenance(
            run_id=agent_input.run_id,
            data_directory=context.data_directory,
            pair=agent_input.pair,
            request=agent_input.search_request,
            inputs=retrieved_assets,
            output_path=output_path,
            analysis=analysis,
            runtime_version=runtime_version,
            data_designation=agent_input.data_designation,
        )
        try:
            output_reference = str(output_path.resolve().relative_to(context.data_directory.resolve()))
        except ValueError:
            output_reference = output_path.name

        context.authorize_tool(
            role=AgentResponsibility.CHANGE_DETECTION,
            tool_name="ledger.append_calc",
            investigation_id=investigation_id,
        )
        calc_record = EvidenceRecord(
            investigation_id=investigation_id,
            evidence_type=EvidenceType.CALC,
            provenance=SourceProvenance(
                source="EarthTrace Change Detection Agent (deterministic NDVI processor)",
                source_file_reference=output_reference,
                retrieval_timestamp=datetime.now(timezone.utc),
                relevant_observation_date=agent_input.pair.later.acquired_at,
            ),
            observation_or_exact_text=(
                f"Deterministic NDVI difference detected {analysis.potentially_changed_pixels} "
                f"potentially changed pixels ({analysis.potential_change_area_m2:.1f} m^2; "
                f"{analysis.percent_valid_area_affected:.2f}% of {analysis.valid_pixels} valid AOI pixels). "
                "This indicates potential spectral change, not confirmed deforestation."
            ),
            method_and_parameters={
                "method": analysis.method,
                "processing_parameters": analysis.processing_parameters,
                "workload_provenance": provenance.model_dump(mode="json"),
                "run_id": str(agent_input.run_id),
                "platform": platform.platform(),
            },
            structured_result=analysis.model_dump(mode="json"),
            verification_status=EvidenceVerificationStatus.UNVERIFIED,
            related_evidence_ids=agent_input.observation_evidence_ids,
            relationships=tuple(
                EvidenceRelationship(
                    related_evidence_id=obs_id,
                    relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                )
                for obs_id in agent_input.observation_evidence_ids
            ),
        )
        persisted = context.ledger.append(calc_record)
        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.CHANGE_DETECTION.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            evidence_ids=(persisted.evidence_id,),
            details={
                "valid_pixels": analysis.valid_pixels,
                "potentially_changed_pixels": analysis.potentially_changed_pixels,
                "potential_change_area_m2": analysis.potential_change_area_m2,
                "data_designation": analysis.data_designation.value,
            },
        )
        finding = StructuredFinding(
            finding=persisted.observation_or_exact_text,
            evidence_ids=(persisted.evidence_id,),
            uncertainty="Potential spectral change requires alternative-explanation review and cannot prove deforestation.",
            limitations=analysis.limitations,
            structured_details={
                "valid_pixels": analysis.valid_pixels,
                "potentially_changed_pixels": analysis.potentially_changed_pixels,
                "potential_change_area_m2": analysis.potential_change_area_m2,
                "percent_valid_area_affected": analysis.percent_valid_area_affected,
            },
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=(persisted.evidence_id,),
            uncertainty=finding.uncertainty,
            limitations=analysis.limitations,
            execution=build_execution_metadata(started_at),
        )
        return ChangeDetectionOutput(
            investigation_id=investigation_id,
            analysis=analysis,
            workload_provenance=provenance,
            calculation_evidence_id=persisted.evidence_id,
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc, component=AgentResponsibility.CHANGE_DETECTION.value
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            limitations=(
                "Change detection failed explicitly without fabricating zero-change results.",
            ),
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return ChangeDetectionOutput(
            investigation_id=investigation_id,
            envelope=envelope,
        )
