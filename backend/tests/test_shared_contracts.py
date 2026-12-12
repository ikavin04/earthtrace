import json
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pydantic import ValidationError

from shared.contracts import (
    AgentError,
    AgentIdentity,
    AgentInputEnvelope,
    AgentOutputEnvelope,
    AgentResponsibility,
    ApprovalContract,
    ApprovalDecision,
    AuditActorType,
    AuditEvent,
    AuditEventType,
    AreaOfInterest,
    CanonicalAction,
    DataDesignation,
    EvidenceRecord,
    EvidenceType,
    EvidenceVerificationStatus,
    ExecutionEnvironment,
    ExecutionMetadata,
    InvestigationCreateInput,
    InvestigationMetadata,
    InvestigationScope,
    InvestigationStatus,
    RasterMetadata,
    SourceProvenance,
    StandardError,
    StructuredFinding,
    WorkloadIdentity,
    WorkloadInputMetadata,
    WorkloadOutputMetadata,
    WorkloadProvenance,
)


UTC_NOW = datetime.now(timezone.utc)
INVESTIGATION_ID = uuid4()


def investigation_scope() -> InvestigationScope:
    return InvestigationScope(
        title="Forest boundary review",
        description="Review a bounded area for an evidence-linked investigation.",
        area_of_interest=AreaOfInterest(
            geometry_type="Polygon",
            coordinates=[30.0, -1.0, 30.1, -1.0, 30.1, -1.1, 30.0, -1.1, 30.0, -1.0],
            coordinate_reference_system="EPSG:4326",
        ),
    )


def source_provenance() -> SourceProvenance:
    return SourceProvenance(
        source="Official public record",
        source_url="https://example.org/record/1",
        retrieval_timestamp=UTC_NOW,
        relevant_observation_date=UTC_NOW - timedelta(days=30),
    )


class InvestigationContractTests(unittest.TestCase):
    def test_valid_investigation_contract_round_trip(self) -> None:
        investigation_id = uuid4()
        metadata = InvestigationMetadata(
            investigation_id=investigation_id,
            status=InvestigationStatus.CREATED,
            scope=investigation_scope(),
            created_by="operator@example.org",
            created_at=UTC_NOW,
            updated_at=UTC_NOW,
        )
        restored = InvestigationMetadata.model_validate_json(metadata.model_dump_json())
        self.assertEqual(restored.investigation_id, investigation_id)
        self.assertEqual(restored.status, InvestigationStatus.CREATED)
        self.assertEqual(restored.created_at.tzinfo.utcoffset(restored.created_at), timedelta(0))

    def test_invalid_investigation_contract_rejects_naive_and_unsupported_fields(self) -> None:
        with self.assertRaises(ValidationError):
            InvestigationCreateInput(
                scope=investigation_scope(),
                created_by="operator",
                unexpected="must fail",
            )
        with self.assertRaisesRegex(ValidationError, "timezone"):
            InvestigationMetadata(
                status=InvestigationStatus.CREATED,
                scope=investigation_scope(),
                created_by="operator",
                created_at=datetime.now(),
                updated_at=datetime.now(timezone.utc),
            )

    def test_invalid_scope_dates_and_geometry_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            InvestigationScope(
                title="No",
                description="Missing a valid polygon",
                area_of_interest=AreaOfInterest(
                    geometry_type="Point",
                    coordinates=[30.0],
                    coordinate_reference_system="EPSG:4326",
                ),
            )
        with self.assertRaises(ValidationError):
            InvestigationScope(
                title="Boundary review",
                description="Invalid date range",
                area_of_interest=AreaOfInterest(
                    geometry_type="Point",
                    coordinates=[30.0, -1.0],
                    coordinate_reference_system="EPSG:4326",
                ),
                requested_start_date=UTC_NOW,
                requested_end_date=UTC_NOW - timedelta(days=1),
            )
        with self.assertRaises(ValidationError):
            AreaOfInterest(
                geometry_type="Point",
                coordinates=[30.0, 91.0],
                coordinate_reference_system="EPSG:4326",
            )

    def test_invalid_crs_format_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            AreaOfInterest(
                geometry_type="Point",
                coordinates=[30.0, -1.0],
                coordinate_reference_system="invented:crs",
            )


class EvidenceContractTests(unittest.TestCase):
    def test_every_evidence_type_is_accepted(self) -> None:
        for evidence_type in EvidenceType:
            record = EvidenceRecord(
                evidence_id=uuid4(),
                investigation_id=INVESTIGATION_ID,
                evidence_type=evidence_type,
                provenance=source_provenance(),
                observation_or_exact_text="A source-anchored observation or document text.",
                verification_status=EvidenceVerificationStatus.UNVERIFIED,
            )
            self.assertEqual(record.evidence_type, evidence_type)

    def test_missing_and_conflicting_evidence_representation(self) -> None:
        missing = EvidenceRecord(
            evidence_id=uuid4(),
            investigation_id=INVESTIGATION_ID,
            evidence_type=EvidenceType.MISSING,
            provenance=source_provenance(),
            observation_or_exact_text="Official permit record was not available.",
            verification_status=EvidenceVerificationStatus.MISSING,
        )
        conflict = EvidenceRecord(
            evidence_id=uuid4(),
            investigation_id=INVESTIGATION_ID,
            evidence_type=EvidenceType.CONFLICT,
            provenance=source_provenance(),
            observation_or_exact_text="The sources disagree on the project boundary.",
            verification_status=EvidenceVerificationStatus.CONTRADICTED,
            related_evidence_ids=(missing.evidence_id,),
        )
        self.assertEqual(missing.verification_status, EvidenceVerificationStatus.MISSING)
        self.assertIn(missing.evidence_id, conflict.related_evidence_ids)

    def test_missing_evidence_must_not_use_inconsistent_status(self) -> None:
        with self.assertRaisesRegex(ValidationError, "MISSING evidence"):
            EvidenceRecord(
                evidence_id=uuid4(),
                investigation_id=INVESTIGATION_ID,
                evidence_type=EvidenceType.MISSING,
                provenance=source_provenance(),
                observation_or_exact_text="Missing record.",
                verification_status=EvidenceVerificationStatus.VERIFIED,
            )

    def test_source_provenance_requires_url_or_file_reference(self) -> None:
        with self.assertRaisesRegex(ValidationError, "source_url or source_file_reference"):
            SourceProvenance(
                source="Official database",
                retrieval_timestamp=UTC_NOW,
            )

    def test_naive_retrieval_timestamp_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValidationError, "timezone"):
            SourceProvenance(
                source="Official database",
                source_file_reference="official/archive.pdf",
                retrieval_timestamp=datetime.now(),
            )

    def test_evidence_round_trip_and_extra_fields_rejected(self) -> None:
        record = EvidenceRecord(
            evidence_id=uuid4(),
            investigation_id=INVESTIGATION_ID,
            evidence_type=EvidenceType.CALC,
            provenance=source_provenance(),
            observation_or_exact_text="Changed pixels: 2.",
            method_and_parameters={"method": "absolute_difference", "threshold": 0.75},
            verification_status=EvidenceVerificationStatus.VERIFIED,
        )
        restored = EvidenceRecord.model_validate_json(record.model_dump_json())
        self.assertEqual(restored.method_and_parameters["threshold"], 0.75)
        with self.assertRaises(ValidationError):
            EvidenceRecord(
                evidence_id=uuid4(),
                investigation_id=INVESTIGATION_ID,
                evidence_type=EvidenceType.CALC,
                provenance=source_provenance(),
                observation_or_exact_text="Secret in record.",
                verification_status=EvidenceVerificationStatus.VERIFIED,
                api_key="must fail",
            )

    def test_hypothesis_cannot_be_promoted_to_verified_and_self_reference_is_invalid(self) -> None:
        with self.assertRaisesRegex(ValidationError, "cannot be marked as verified"):
            EvidenceRecord(
                investigation_id=INVESTIGATION_ID,
                evidence_type=EvidenceType.HYP,
                provenance=source_provenance(),
                observation_or_exact_text="A possible seasonal explanation.",
                verification_status=EvidenceVerificationStatus.VERIFIED,
            )
        evidence_id = uuid4()
        with self.assertRaisesRegex(ValidationError, "cannot relate to itself"):
            EvidenceRecord(
                evidence_id=evidence_id,
                investigation_id=INVESTIGATION_ID,
                evidence_type=EvidenceType.OBS,
                provenance=source_provenance(),
                observation_or_exact_text="A source-anchored observation.",
                verification_status=EvidenceVerificationStatus.UNVERIFIED,
                related_evidence_ids=(evidence_id,),
            )


class AgentContractTests(unittest.TestCase):
    def test_agent_input_and_output_round_trip(self) -> None:
        identity = AgentIdentity(
            role=AgentResponsibility.CHANGE_DETECTION,
            responsibility="Perform deterministic raster change analysis.",
            invocation_id=uuid4(),
        )
        started = UTC_NOW - timedelta(seconds=1)
        envelope = AgentOutputEnvelope(
            investigation_id=uuid4(),
            agent=identity,
            findings=(
                StructuredFinding(
                    finding="Two valid pixels changed.",
                    evidence_ids=(uuid4(),),
                    uncertainty="Synthetic result only.",
                    limitations=("No satellite-domain validation.",),
                    structured_details={"changed_pixel_count": 2},
                ),
            ),
            evidence_ids=(uuid4(),),
            execution=ExecutionMetadata(
                started_at=started,
                completed_at=UTC_NOW,
                attempt_number=1,
                duration_seconds=1.0,
            ),
        )
        restored = AgentOutputEnvelope.model_validate_json(envelope.model_dump_json())
        self.assertEqual(restored.findings[0].structured_details["changed_pixel_count"], 2)

        AgentInputEnvelope(
            investigation_id=uuid4(),
            agent=identity,
            evidence_ids=(uuid4(),),
            input_payload={"observation_ids": ["OBS-1"]},
            requested_at=UTC_NOW,
        )

    def test_agent_output_rejects_success_findings_with_errors(self) -> None:
        identity = AgentIdentity(
            role=AgentResponsibility.CHANGE_DETECTION,
            responsibility="Perform deterministic raster change analysis.",
            invocation_id=uuid4(),
        )
        with self.assertRaisesRegex(ValidationError, "must not contain successful findings"):
            AgentOutputEnvelope(
                investigation_id=uuid4(),
                agent=identity,
                findings=(StructuredFinding(finding="This is not a successful result."),
                           ),
                errors=(AgentError(
                    stable_code="RASTER.INVALID_GRID",
                    message="The raster grids do not align.",
                    retryable=False,
                    component="geospatial",
                ),),
                execution=ExecutionMetadata(
                    started_at=UTC_NOW,
                    completed_at=UTC_NOW,
                    attempt_number=1,
                    duration_seconds=0.0,
                ),
            )

    def test_agent_contract_rejects_unexpected_fields_and_bad_error_code(self) -> None:
        identity = AgentIdentity(
            role=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR,
            responsibility="Challenge unsupported claims with original evidence.",
            invocation_id=uuid4(),
        )
        with self.assertRaises(ValidationError):
            AgentInputEnvelope(
                investigation_id=uuid4(),
                agent=identity,
                input_payload={},
                requested_at=UTC_NOW,
                prompt="must fail",
            )
        with self.assertRaises(ValidationError):
            AgentError(
                stable_code="lowercase.invalid",
                message="Invalid.",
                retryable=False,
                component="agent",
            )
        with self.assertRaisesRegex(ValidationError, "secret-bearing fields"):
            AgentError(
                stable_code="AGENT.FAILURE",
                message="Safe error text.",
                retryable=False,
                component="agent",
                details={"nested": {"access_token": "must not enter an error"}},
            )


class ApprovalContractTests(unittest.TestCase):
    def test_valid_approval_and_rejection_contracts(self) -> None:
        action_id = uuid4()
        investigation_id = uuid4()
        action_hash = "a" * 64
        approved = ApprovalContract(
            approval_id=uuid4(),
            investigation_id=investigation_id,
            action_id=action_id,
            action_hash=action_hash,
            decision=ApprovalDecision.APPROVED,
            reviewer_identity="reviewer@example.org",
            timestamp=UTC_NOW,
            expires_at=UTC_NOW + timedelta(hours=1),
        )
        rejection = approved.model_copy(update={"decision": ApprovalDecision.REJECTED})
        self.assertEqual(rejection.decision, ApprovalDecision.REJECTED)

    def test_expiry_must_follow_timestamp_and_hash_must_be_sha256(self) -> None:
        with self.assertRaisesRegex(ValidationError, "expires_at"):
            ApprovalContract(
                approval_id=uuid4(),
                investigation_id=uuid4(),
                action_id=uuid4(),
                action_hash="b" * 64,
                decision=ApprovalDecision.APPROVED,
                reviewer_identity="reviewer",
                timestamp=UTC_NOW,
                expires_at=UTC_NOW,
            )
        with self.assertRaises(ValidationError):
            CanonicalAction(
                action_id=uuid4(),
                investigation_id=uuid4(),
                action_type="submit_records_request",
                canonical_parameters={"authority": "Agency"},
                action_hash="not-a-sha256",
            )

    def test_security_sensitive_contract_rejects_extra_fields(self) -> None:
        with self.assertRaises(ValidationError):
            CanonicalAction(
                action_id=uuid4(),
                investigation_id=uuid4(),
                action_type="submit_records_request",
                canonical_parameters={"authority": "Agency"},
                action_hash="c" * 64,
                credentials="must fail",
            )


class AuditContractTests(unittest.TestCase):
    def test_audit_event_round_trip_and_extra_fields_rejected(self) -> None:
        event = AuditEvent(
            event_id=uuid4(),
            investigation_id=uuid4(),
            actor="change_detection",
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            timestamp=UTC_NOW,
            evidence_ids=(uuid4(),),
            details={"decision": "planned", "retryable": False},
        )
        restored = AuditEvent.model_validate_json(event.model_dump_json())
        self.assertEqual(restored.details["decision"], "planned")
        with self.assertRaises(ValidationError):
            AuditEvent(
                event_id=uuid4(),
                investigation_id=uuid4(),
                actor="system",
                actor_type=AuditActorType.SYSTEM,
                event_type=AuditEventType.TOOL_EXECUTED,
                timestamp=UTC_NOW,
                secret="must fail",
            )

    def test_naive_audit_timestamp_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValidationError, "timezone"):
            AuditEvent(
                event_id=uuid4(),
                investigation_id=uuid4(),
                actor="system",
                actor_type=AuditActorType.SYSTEM,
                event_type=AuditEventType.TOOL_EXECUTED,
                timestamp=datetime.now(),
            )


class WorkloadContractTests(unittest.TestCase):
    def test_synthetic_workload_round_trip(self) -> None:
        workload = WorkloadIdentity(
            workload_id=uuid4(),
            name="synthetic-raster-change",
            version="1.0.0",
            data_designation=DataDesignation.SYNTHETIC,
        )
        environment = ExecutionEnvironment(
            runtime="python",
            runtime_version="3.10.11",
            operating_system="linux",
            provider="ec2",
            sandbox_id="sbx_test",
            dependency_versions={"numpy": "2.2.6", "rasterio": "1.4.3"},
        )
        raster = RasterMetadata(
            crs="EPSG:32643",
            width=3,
            height=3,
            resolution_x=30.0,
            resolution_y=30.0,
            resolution_units="metres",
        )
        provenance = WorkloadProvenance(
            workload=workload,
            inputs=(WorkloadInputMetadata(
                input_id=uuid4(),
                file_name="baseline.tif",
                sha256="a" * 64,
                byte_size=1024,
                media_type="image/tiff",
                raster=raster,
            ),),
            outputs=(WorkloadOutputMetadata(
                output_id=uuid4(),
                file_name="result.json",
                sha256="b" * 64,
                byte_size=512,
                media_type="application/json",
            ),),
            processing_parameters={"threshold": 0.75, "method": "absolute_difference"},
            environment=environment,
        )
        restored = WorkloadProvenance.model_validate_json(provenance.model_dump_json())
        self.assertEqual(restored.workload.data_designation, DataDesignation.SYNTHETIC)
        self.assertEqual(restored.inputs[0].raster.crs, "EPSG:32643")

    def test_real_workload_requires_source_and_acquisition_dates(self) -> None:
        identity = WorkloadIdentity(
            workload_id=uuid4(),
            name="real-raster-change",
            version="1.0.0",
            data_designation=DataDesignation.REAL,
        )
        environment = ExecutionEnvironment(runtime="python", runtime_version="3.10")
        with self.assertRaisesRegex(ValidationError, "source_identifier"):
            WorkloadProvenance(workload=identity, environment=environment)
        with self.assertRaisesRegex(ValidationError, "acquisition dates"):
            WorkloadProvenance(
                workload=identity,
                source_identifier="COPERNICUS-SENTINEL-2",
                environment=environment,
            )

    def test_invalid_hash_crs_and_numerical_metadata_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            WorkloadInputMetadata(
                input_id=uuid4(),
                file_name="baseline.tif",
                sha256="not-a-hash",
                byte_size=1024,
                media_type="image/tiff",
            )
        with self.assertRaises(ValidationError):
            RasterMetadata(
                crs="not-a-crs",
                width=3,
                height=3,
                resolution_x=30.0,
                resolution_y=30.0,
                resolution_units="metres",
            )
        with self.assertRaises(ValidationError):
            RasterMetadata(
                crs="EPSG:4326",
                width=0,
                height=3,
                resolution_x=-30.0,
                resolution_y=30.0,
                resolution_units="metres",
            )


class StandardErrorContractTests(unittest.TestCase):
    def test_standard_error_round_trip_and_extra_fields_rejected(self) -> None:
        error = StandardError(
            code="SANDBOX.TIMEOUT",
            message="The sandbox operation timed out.",
            retryable=True,
            component="sandcovery",
            investigation_id=uuid4(),
            details={"timeout_seconds": 120},
        )
        restored = StandardError.model_validate_json(error.model_dump_json())
        self.assertEqual(restored.details["timeout_seconds"], 120)
        with self.assertRaises(ValidationError):
            StandardError(
                code="SANDBOX.TIMEOUT",
                message="The sandbox operation timed out.",
                retryable=True,
                component="sandcovery",
                api_key="must fail",
            )
        with self.assertRaisesRegex(ValidationError, "secret-bearing fields"):
            StandardError(
                code="SANDBOX.FAILURE",
                message="Safe error text.",
                retryable=False,
                component="sandcovery",
                details={"api_key": "must not enter an error"},
            )


if __name__ == "__main__":
    unittest.main()
