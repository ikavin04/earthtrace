import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from pydantic import ValidationError

from evidence.ledger import EvidenceLedger, EvidenceLedgerError
from services.audit import AuditEventError, AuditEventService
from services.evidence_policy_validator import EvidencePolicyValidator
from services.foundation import EarthTraceFoundation
from services.human_review import HumanReviewError, HumanReviewService
from services.investigation_state import InvestigationStateMachine
from services.persistence import SQLiteDatabase
from shared.contracts import (
    ApprovalCheck,
    ApprovalDecision,
    AuditActorType,
    AuditEvent,
    AuditEventType,
    ClaimType,
    DataDesignation,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    ExecutionEnvironment,
    HumanReviewDecision,
    HumanReviewOutcome,
    InvestigationCreateInput,
    InvestigationMetadata,
    InvestigationScope,
    InvestigationStatus,
    InvestigationTransitionRequest,
    MaterialClaim,
    RasterMetadata,
    SourceProvenance,
    ValidationRequest,
    ValidationStatus,
    WorkloadIdentity,
    WorkloadInputMetadata,
    WorkloadProvenance,
)


NOW = datetime.now(timezone.utc)


class FoundationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "earthtrace.sqlite3"
        self.database = SQLiteDatabase(self.database_path)
        self.audit = AuditEventService(self.database)
        self.ledger = EvidenceLedger(self.database)
        self.validator = EvidencePolicyValidator(self.ledger)
        self.state = InvestigationStateMachine(database=self.database)
        self.investigation_id = uuid4()
        self.state.register(
            InvestigationMetadata(
                investigation_id=self.investigation_id,
                status=InvestigationStatus.CREATED,
                scope=InvestigationScope(
                    title="Ledger test",
                    description="A bounded investigation used for evidence-ledger tests.",
                    area_of_interest={
                        "geometry_type": "Polygon",
                        "coordinates": [
                            30.0, -1.0, 30.1, -1.0, 30.1, -1.1,
                            30.0, -1.1, 30.0, -1.0,
                        ],
                        "coordinate_reference_system": "EPSG:4326",
                    },
                ),
                created_by="test",
                created_at=NOW,
                updated_at=NOW,
            )
        )

    def tearDown(self) -> None:
        self.database.close()
        self.temporary_directory.cleanup()

    def evidence(
        self,
        evidence_type: EvidenceType = EvidenceType.OBS,
        *,
        status: EvidenceVerificationStatus = EvidenceVerificationStatus.VERIFIED,
        structured_result: dict | None = None,
        method_and_parameters: dict | None = None,
        investigation_id=None,
        related_evidence_ids=(),
        relationships=(),
        evidence_id=None,
    ) -> EvidenceRecord:
        return EvidenceRecord(
            evidence_id=evidence_id or uuid4(),
            investigation_id=investigation_id or self.investigation_id,
            evidence_type=evidence_type,
            provenance=SourceProvenance(
                source="Verified test source",
                source_url="https://example.org/source",
                retrieval_timestamp=NOW,
                relevant_observation_date=NOW,
            ),
            observation_or_exact_text=f"Test record of type {evidence_type.value}.",
            method_and_parameters=method_and_parameters or {},
            structured_result=structured_result or {},
            verification_status=status,
            related_evidence_ids=related_evidence_ids,
            relationships=relationships,
        )


class EvidenceLedgerTests(FoundationTestCase):
    def test_round_trip_relationships_and_query_filters_preserve_original_record(self) -> None:
        source = self.ledger.append(self.evidence())
        calculation = self.ledger.append(
            self.evidence(
                EvidenceType.CALC,
                structured_result={"changed_pixel_count": 2},
                method_and_parameters={"method": "absolute_difference", "threshold": 0.75},
                relationships=(
                    EvidenceRelationship(
                        related_evidence_id=source.evidence_id,
                        relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                    ),
                ),
            )
        )
        self.assertEqual(self.ledger.get(calculation.evidence_id), calculation)
        self.assertEqual(
            self.ledger.relationships_for(calculation.evidence_id),
            ((source.evidence_id, EvidenceRelationshipType.DERIVED_FROM),),
        )
        filtered = self.ledger.list_for_investigation(
            self.investigation_id,
            evidence_type=EvidenceType.CALC,
            verification_status=EvidenceVerificationStatus.VERIFIED,
        )
        self.assertEqual(filtered, (calculation,))

    def test_append_and_bundle_return_persisted_records(self) -> None:
        single = self.evidence()
        self.assertEqual(self.ledger.append(single), single)

        bundled = (self.evidence(), self.evidence(EvidenceType.CALC))
        self.assertEqual(self.ledger.append_bundle(bundled), bundled)
        self.assertEqual(
            tuple(self.ledger.get(record.evidence_id) for record in bundled),
            bundled,
        )

    def test_bundle_supports_forward_and_backward_relationships(self) -> None:
        first_id = uuid4()
        second_id = uuid4()
        first = self.evidence(
            EvidenceType.OBS,
            evidence_id=first_id,
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=second_id,
                    relationship_type=EvidenceRelationshipType.SUPPORTS,
                ),
            ),
        )
        second = self.evidence(
            EvidenceType.CALC,
            evidence_id=second_id,
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=first_id,
                    relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                ),
            ),
        )

        self.assertEqual(self.ledger.append_bundle((first, second)), (first, second))
        self.assertEqual(
            self.ledger.relationships_for(first_id),
            ((second_id, EvidenceRelationshipType.SUPPORTS),),
        )
        self.assertEqual(
            self.ledger.relationships_for(second_id),
            ((first_id, EvidenceRelationshipType.DERIVED_FROM),),
        )

    def test_bundle_preserves_distinct_relationship_types_between_same_records(self) -> None:
        first_id = uuid4()
        second_id = uuid4()
        first = self.evidence(
            EvidenceType.OBS,
            evidence_id=first_id,
            related_evidence_ids=(second_id,),
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=second_id,
                    relationship_type=EvidenceRelationshipType.SUPPORTS,
                ),
            ),
        )
        second = self.evidence(
            EvidenceType.CALC,
            evidence_id=second_id,
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=first_id,
                    relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                ),
            ),
        )

        persisted = self.ledger.append_bundle((first, second))
        self.assertEqual(persisted, (first, second))
        self.assertEqual(
            self.ledger.relationships_for(first_id),
            (
                (second_id, EvidenceRelationshipType.RELATED),
                (second_id, EvidenceRelationshipType.SUPPORTS),
            ),
        )
        self.assertEqual(
            self.ledger.relationships_for(second_id),
            ((first_id, EvidenceRelationshipType.DERIVED_FROM),),
        )

    def test_bundle_rejects_empty_cross_investigation_and_self_referencing_records(self) -> None:
        with self.assertRaises(EvidenceLedgerError) as empty:
            self.ledger.append_bundle(())
        self.assertEqual(empty.exception.code, "EVIDENCE.EMPTY_BUNDLE")

        other_investigation = uuid4()
        self.state.register(
            InvestigationMetadata(
                investigation_id=other_investigation,
                status=InvestigationStatus.CREATED,
                scope=InvestigationScope(
                    title="Other bundle investigation",
                    description="Verify bundle records cannot span investigations.",
                    area_of_interest={
                        "geometry_type": "Point",
                        "coordinates": [30.0, -1.0],
                        "coordinate_reference_system": "EPSG:4326",
                    },
                ),
                created_by="test",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        local = self.evidence()
        foreign = self.evidence(investigation_id=other_investigation)
        with self.assertRaises(EvidenceLedgerError) as mismatch:
            self.ledger.append_bundle((local, foreign))
        self.assertEqual(mismatch.exception.code, "EVIDENCE.INVESTIGATION_MISMATCH")
        for record in (local, foreign):
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)

        self_id = uuid4()
        self_referencing = EvidenceRecord.model_construct(
            evidence_id=self_id,
            investigation_id=self.investigation_id,
            evidence_type=EvidenceType.OBS,
            provenance=local.provenance,
            observation_or_exact_text="Bypassed model validation self-reference.",
            method_and_parameters={},
            structured_result={},
            verification_status=EvidenceVerificationStatus.UNVERIFIED,
            related_evidence_ids=(self_id,),
            relationships=(),
        )
        companion = self.evidence()
        initial_audit_count = len(self.audit.list_for_investigation(self.investigation_id))
        with self.assertRaises(EvidenceLedgerError) as self_ref:
            self.ledger.append_bundle((companion, self_referencing))
        self.assertEqual(self_ref.exception.code, "EVIDENCE.SELF_REFERENCE")
        for record in (companion, self_referencing):
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)
        self.assertEqual(
            len(self.audit.list_for_investigation(self.investigation_id)),
            initial_audit_count,
        )

    def test_bundle_rejects_missing_and_cross_investigation_targets(self) -> None:
        absent = uuid4()
        missing_record = self.evidence(
            EvidenceType.CALC,
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=absent,
                    relationship_type=EvidenceRelationshipType.SUPPORTS,
                ),
            ),
        )
        extra_record = self.evidence()
        with self.assertRaises(EvidenceLedgerError) as missing:
            self.ledger.append_bundle((extra_record, missing_record))
        self.assertEqual(missing.exception.code, "EVIDENCE.REFERENCE_NOT_FOUND")
        for record in (extra_record, missing_record):
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)

        foreign_investigation_id = uuid4()
        self.state.register(
            InvestigationMetadata(
                investigation_id=foreign_investigation_id,
                status=InvestigationStatus.CREATED,
                scope=InvestigationScope(
                    title="Foreign bundle target",
                    description="A separate investigation used to verify relationship ownership.",
                    area_of_interest={
                        "geometry_type": "Point",
                        "coordinates": [30.0, -1.0],
                        "coordinate_reference_system": "EPSG:4326",
                    },
                ),
                created_by="test",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        foreign = self.ledger.append(
            self.evidence(investigation_id=foreign_investigation_id)
        )
        local = self.evidence(
            EvidenceType.CALC,
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=foreign.evidence_id,
                    relationship_type=EvidenceRelationshipType.SUPPORTS,
                ),
            ),
        )
        companion = self.evidence()
        with self.assertRaises(EvidenceLedgerError) as mismatch:
            self.ledger.append_bundle((companion, local))
        self.assertEqual(mismatch.exception.code, "EVIDENCE.INVESTIGATION_MISMATCH")
        for record in (companion, local):
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)

    def test_bundle_rejects_duplicate_evidence_ids_before_persistence(self) -> None:
        evidence_id = uuid4()
        records = (
            self.evidence(evidence_id=evidence_id),
            self.evidence(EvidenceType.CALC, evidence_id=evidence_id),
        )
        with self.assertRaises(EvidenceLedgerError) as raised:
            self.ledger.append_bundle(records)
        self.assertEqual(raised.exception.code, "EVIDENCE.PERSISTENCE_CONFLICT")
        with self.assertRaises(EvidenceLedgerError):
            self.ledger.get(evidence_id)

    def test_bundle_record_insert_failure_rolls_back_all_records_and_audit(self) -> None:
        records = (self.evidence(), self.evidence(EvidenceType.CALC))
        initial_audit_count = len(
            self.audit.list_for_investigation(self.investigation_id)
        )
        with self.database.transaction() as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_test_calculation
                BEFORE INSERT ON evidence_records
                WHEN NEW.evidence_type = 'CALC'
                BEGIN
                    SELECT RAISE(ABORT, 'test evidence insertion failure');
                END
                """
            )
        try:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.append_bundle(records)
        finally:
            with self.database.transaction() as connection:
                connection.execute("DROP TRIGGER reject_test_calculation")

        for record in records:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)
        self.assertEqual(
            len(self.audit.list_for_investigation(self.investigation_id)),
            initial_audit_count,
        )

    def test_bundle_relationship_insert_failure_rolls_back_all_records_and_audit(self) -> None:
        first_id = uuid4()
        second_id = uuid4()
        records = (
            self.evidence(
                EvidenceType.OBS,
                evidence_id=first_id,
                relationships=(
                    EvidenceRelationship(
                        related_evidence_id=second_id,
                        relationship_type=EvidenceRelationshipType.SUPPORTS,
                    ),
                ),
            ),
            self.evidence(EvidenceType.CALC, evidence_id=second_id),
        )
        initial_audit_count = len(
            self.audit.list_for_investigation(self.investigation_id)
        )
        with self.database.transaction() as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_test_relationship
                BEFORE INSERT ON evidence_relationships
                BEGIN
                    SELECT RAISE(ABORT, 'test relationship insertion failure');
                END
                """
            )
        try:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.append_bundle(records)
        finally:
            with self.database.transaction() as connection:
                connection.execute("DROP TRIGGER reject_test_relationship")

        for record in records:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)
        self.assertEqual(self.ledger.relationships_for(first_id), ())
        self.assertEqual(self.ledger.relationships_for(second_id), ())
        self.assertEqual(
            len(self.audit.list_for_investigation(self.investigation_id)),
            initial_audit_count,
        )

    def test_bundle_audit_insert_failure_rolls_back_all_records_and_relationships(self) -> None:
        first_id = uuid4()
        second_id = uuid4()
        records = (
            self.evidence(EvidenceType.OBS, evidence_id=first_id),
            self.evidence(
                EvidenceType.CALC,
                evidence_id=second_id,
                relationships=(
                    EvidenceRelationship(
                        related_evidence_id=first_id,
                        relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                    ),
                ),
            ),
        )
        initial_audit_count = len(
            self.audit.list_for_investigation(self.investigation_id)
        )
        with self.database.transaction() as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_test_evidence_audit
                BEFORE INSERT ON audit_events
                WHEN NEW.event_type = 'EVIDENCE_CREATED'
                BEGIN
                    SELECT RAISE(ABORT, 'test audit insertion failure');
                END
                """
            )
        try:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.append_bundle(records)
        finally:
            with self.database.transaction() as connection:
                connection.execute("DROP TRIGGER reject_test_evidence_audit")

        for record in records:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)
        self.assertEqual(self.ledger.relationships_for(first_id), ())
        self.assertEqual(self.ledger.relationships_for(second_id), ())
        self.assertEqual(
            len(self.audit.list_for_investigation(self.investigation_id)),
            initial_audit_count,
        )

    def test_bundle_additional_audit_insert_failure_rolls_back_all_records_and_relationships(
        self,
    ) -> None:
        first_id = uuid4()
        second_id = uuid4()
        records = (
            self.evidence(EvidenceType.OBS, evidence_id=first_id),
            self.evidence(
                EvidenceType.CALC,
                evidence_id=second_id,
                relationships=(
                    EvidenceRelationship(
                        related_evidence_id=first_id,
                        relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                    ),
                ),
            ),
        )
        initial_audit_count = len(
            self.audit.list_for_investigation(self.investigation_id)
        )
        bad_additional_event = AuditEvent(
            investigation_id=self.investigation_id,
            actor="test",
            actor_type=AuditActorType.SYSTEM,
            event_type=AuditEventType.EVIDENCE_VALIDATED,
            evidence_ids=(uuid4(),),
        )
        with self.assertRaises(EvidenceLedgerError) as raised:
            self.ledger.append_bundle(
                records,
                additional_audit_events=(bad_additional_event,),
            )
        self.assertEqual(raised.exception.code, "EVIDENCE.PERSISTENCE_CONFLICT")
        for record in records:
            with self.assertRaises(EvidenceLedgerError):
                self.ledger.get(record.evidence_id)
        self.assertEqual(self.ledger.relationships_for(first_id), ())
        self.assertEqual(self.ledger.relationships_for(second_id), ())
        self.assertEqual(
            len(self.audit.list_for_investigation(self.investigation_id)),
            initial_audit_count,
        )

    def test_append_rejects_missing_cross_investigation_and_duplicate_references(self) -> None:
        absent = uuid4()
        with self.assertRaises(EvidenceLedgerError) as missing:
            self.ledger.append(
                self.evidence(
                    relationships=(
                        EvidenceRelationship(
                            related_evidence_id=absent,
                            relationship_type=EvidenceRelationshipType.SUPPORTS,
                        ),
                    )
                )
            )
        self.assertEqual(missing.exception.code, "EVIDENCE.REFERENCE_NOT_FOUND")

        other_investigation = uuid4()
        self.state.register(
            InvestigationMetadata(
                investigation_id=other_investigation,
                status=InvestigationStatus.CREATED,
                scope=InvestigationScope(
                    title="Other investigation",
                    description="A second investigation used for reference isolation tests.",
                    area_of_interest={
                        "geometry_type": "Point",
                        "coordinates": [30.0, -1.0],
                        "coordinate_reference_system": "EPSG:4326",
                    },
                ),
                created_by="test",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        foreign_record = self.ledger.append(self.evidence(investigation_id=other_investigation))
        with self.assertRaises(EvidenceLedgerError) as mismatch:
            self.ledger.append(
                self.evidence(
                    relationships=(
                        EvidenceRelationship(
                            related_evidence_id=foreign_record.evidence_id,
                            relationship_type=EvidenceRelationshipType.SUPPORTS,
                        ),
                    )
                )
            )
        self.assertEqual(mismatch.exception.code, "EVIDENCE.INVESTIGATION_MISMATCH")

        fixed_id = uuid4()
        self.ledger.append(self.evidence(evidence_id=fixed_id))
        with self.assertRaises(EvidenceLedgerError):
            self.ledger.append(self.evidence(evidence_id=fixed_id))

    def test_evidence_records_are_database_enforced_append_only(self) -> None:
        record = self.ledger.append(self.evidence())
        with self.database.transaction() as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "UPDATE evidence_records SET record_json = '{}' WHERE evidence_id = ?",
                    (str(record.evidence_id),),
                )
        with self.database.transaction() as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "DELETE FROM evidence_records WHERE evidence_id = ?",
                    (str(record.evidence_id),),
                )

    def test_failed_additional_audit_write_rolls_back_evidence_append(self) -> None:
        record = self.evidence()
        with self.assertRaises(EvidenceLedgerError) as raised:
            self.ledger.append(
                record,
                additional_audit_events=(
                    AuditEvent(
                        investigation_id=uuid4(),
                        actor="test",
                        actor_type=AuditActorType.SYSTEM,
                        event_type=AuditEventType.EVIDENCE_VALIDATED,
                    ),
                ),
            )
        self.assertEqual(raised.exception.code, "EVIDENCE.AUDIT_INVESTIGATION_MISMATCH")
        with self.assertRaises(EvidenceLedgerError):
            self.ledger.get(record.evidence_id)

    def test_concurrent_appends_keep_all_unique_records(self) -> None:
        records = [self.evidence() for _ in range(12)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            inserted = list(pool.map(self.ledger.append, records))
        self.assertEqual(len(inserted), 12)
        self.assertEqual(
            len(self.ledger.list_for_investigation(self.investigation_id, limit=20)),
            12,
        )

    def test_ledger_and_audit_survive_database_restart(self) -> None:
        record = self.ledger.append(self.evidence())
        self.database.close()
        restarted_database = SQLiteDatabase(self.database_path)
        try:
            restarted_ledger = EvidenceLedger(restarted_database)
            restarted_audit = AuditEventService(restarted_database)
            self.assertEqual(restarted_ledger.get(record.evidence_id), record)
            self.assertEqual(
                restarted_audit.list_for_investigation(self.investigation_id)[-1].event_type,
                AuditEventType.EVIDENCE_CREATED,
            )
        finally:
            restarted_database.close()
            self.database = SQLiteDatabase(":memory:")


class AuditEventTests(FoundationTestCase):
    def test_concurrent_audit_inserts_from_independent_database_instances(self) -> None:
        second_database = SQLiteDatabase(self.database_path)
        second_audit = AuditEventService(second_database)
        events = tuple(
            AuditEvent(
                investigation_id=self.investigation_id,
                actor=f"worker-{index}",
                actor_type=AuditActorType.SYSTEM,
                event_type=AuditEventType.AGENT_DECISION,
            )
            for index in range(2)
        )
        barrier = Barrier(2)

        def append(audit: AuditEventService, event: AuditEvent) -> AuditEvent:
            barrier.wait()
            return audit.append(event)

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(
                    pool.map(
                        append,
                        (self.audit, second_audit),
                        events,
                    )
                )
            self.assertEqual({event.event_id for event in results}, {event.event_id for event in events})
            saved_ids = {
                event.event_id
                for event in self.audit.list_for_investigation(self.investigation_id)
            }
            self.assertTrue({event.event_id for event in events}.issubset(saved_ids))
        finally:
            second_database.close()

    def test_sensitive_detail_keys_are_redacted_and_order_is_queryable(self) -> None:
        event = AuditEvent(
            investigation_id=self.investigation_id,
            actor="test-service",
            actor_type=AuditActorType.SERVICE,
            event_type=AuditEventType.TOOL_EXECUTED,
            details={
                "status": "failed",
                "nested": {"api_key": "do-not-store", "safe": "kept"},
            },
        )
        saved = self.audit.append(event)
        self.assertEqual(saved.details["nested"]["api_key"], "[REDACTED]")
        events = self.audit.list_for_investigation(self.investigation_id)
        self.assertEqual(events[-1], saved)
        self.assertEqual(len(events), 2)
        self.assertNotIn(
            "do-not-store",
            self.database_path.read_bytes().decode("utf-8", errors="ignore"),
        )

    def test_audit_history_cannot_be_updated_or_deleted(self) -> None:
        event = self.audit.append(
            AuditEvent(
                investigation_id=self.investigation_id,
                actor="test",
                actor_type=AuditActorType.SYSTEM,
                event_type=AuditEventType.AGENT_DECISION,
            )
        )
        with self.database.transaction() as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "UPDATE audit_events SET event_json = '{}' WHERE event_id = ?",
                    (str(event.event_id),),
                )
        with self.database.transaction() as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "DELETE FROM audit_events WHERE event_id = ?",
                    (str(event.event_id),),
                )

    def test_audit_rejects_unknown_investigation_and_duplicate_event_ids(self) -> None:
        event = AuditEvent(
            investigation_id=self.investigation_id,
            actor="test",
            actor_type=AuditActorType.SYSTEM,
            event_type=AuditEventType.AGENT_DECISION,
        )
        self.audit.append(event)
        with self.assertRaises(AuditEventError):
            self.audit.append(event)
        with self.assertRaises(AuditEventError):
            self.audit.append(
                AuditEvent(
                    investigation_id=uuid4(),
                    actor="test",
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.AGENT_DECISION,
                )
            )
        with self.assertRaises(AuditEventError):
            self.audit.append(
                AuditEvent(
                    investigation_id=self.investigation_id,
                    actor="test",
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.EVIDENCE_VALIDATED,
                    evidence_ids=(uuid4(),),
                )
            )


class HumanReviewServiceTests(FoundationTestCase):
    def test_only_authenticated_review_service_can_append_human_evidence(self) -> None:
        proposed_record = EvidenceRecord(
            investigation_id=self.investigation_id,
            evidence_type=EvidenceType.HUMAN,
            provenance=SourceProvenance(
                source="Claimed reviewer",
                source_file_reference="human-review:untrusted",
                retrieval_timestamp=NOW,
            ),
            observation_or_exact_text="Untrusted human review.",
            structured_result={"decision": "APPROVED"},
            verification_status=EvidenceVerificationStatus.VERIFIED,
        )
        with self.assertRaises(EvidenceLedgerError) as direct_append:
            self.ledger.append(proposed_record)
        self.assertEqual(
            direct_append.exception.code,
            "HUMAN_REVIEW.TRUSTED_SERVICE_REQUIRED",
        )
        with self.assertRaises(EvidenceLedgerError) as direct_bundle:
            self.ledger.append_bundle((proposed_record,))
        self.assertEqual(
            direct_bundle.exception.code,
            "HUMAN_REVIEW.TRUSTED_SERVICE_REQUIRED",
        )
        with self.assertRaises(EvidenceLedgerError) as mixed_bundle:
            self.ledger.append_bundle(
                (self.evidence(EvidenceType.OBS), proposed_record)
            )
        self.assertEqual(
            mixed_bundle.exception.code,
            "HUMAN_REVIEW.TRUSTED_SERVICE_REQUIRED",
        )

        decision = HumanReviewDecision(
            investigation_id=self.investigation_id,
            reviewer_identity="unverified-reviewer",
            decision=HumanReviewOutcome.APPROVED,
            timestamp=NOW,
        )
        unavailable = HumanReviewService(
            ledger=self.ledger,
            database=self.database,
            reviewer_authenticator=None,
        )
        with self.assertRaises(HumanReviewError) as no_authenticator:
            unavailable.record_decision(decision)
        self.assertEqual(
            no_authenticator.exception.error.code,
            "HUMAN_REVIEW.AUTHENTICATOR_UNAVAILABLE",
        )
        with self.assertRaises(HumanReviewError) as unauthenticated:
            HumanReviewService(
                ledger=self.ledger,
                database=self.database,
                reviewer_authenticator=lambda _identity: False,
            ).record_decision(decision)
        self.assertEqual(
            unauthenticated.exception.error.code,
            "HUMAN_REVIEW.UNAUTHENTICATED",
        )
        self.assertEqual(
            self.ledger.list_for_investigation(
                self.investigation_id,
                evidence_type=EvidenceType.HUMAN,
            ),
            (),
        )
        security_events = [
            item
            for item in self.audit.list_for_investigation(self.investigation_id)
            if item.event_type == AuditEventType.SECURITY_DECISION
        ]
        self.assertEqual(len(security_events), 2)

    def test_authenticated_review_service_persists_human_evidence(self) -> None:
        decision = HumanReviewDecision(
            investigation_id=self.investigation_id,
            reviewer_identity="authenticated-reviewer",
            decision=HumanReviewOutcome.APPROVED,
            timestamp=NOW,
            comments="Authenticated approval.",
        )
        service = HumanReviewService(
            ledger=self.ledger,
            database=self.database,
            reviewer_authenticator=lambda identity: identity == "authenticated-reviewer",
        )

        saved = service.record_decision(decision)

        self.assertEqual(saved.evidence_type, EvidenceType.HUMAN)
        self.assertEqual(self.ledger.get(saved.evidence_id), saved)
        self.assertEqual(
            self.ledger.list_for_investigation(
                self.investigation_id,
                evidence_type=EvidenceType.HUMAN,
            ),
            (saved,),
        )
        with self.assertRaises(EvidenceLedgerError) as non_human:
            self.ledger._append_authenticated_human_review(
                self.evidence(EvidenceType.OBS),
                (),
            )
        self.assertEqual(
            non_human.exception.code,
            "HUMAN_REVIEW.INVALID_EVIDENCE_TYPE",
        )
        self.assertIn(
            AuditEventType.HUMAN_APPROVAL,
            {
                event.event_type
                for event in self.audit.list_for_investigation(self.investigation_id)
            },
        )


class EvidencePolicyValidatorTests(FoundationTestCase):
    def _request(
        self,
        claim_type: ClaimType,
        evidence_ids: tuple | None,
        *,
        material: bool = True,
        **claim_fields,
    ) -> ValidationRequest:
        claim = MaterialClaim(
            investigation_id=self.investigation_id,
            statement="Typed test claim.",
            claim_type=claim_type,
            evidence_ids=evidence_ids or (),
            material=material,
            **claim_fields,
        )
        return ValidationRequest(
            investigation_id=self.investigation_id,
            claims=(claim,),
        )

    def test_supported_material_claim_passes_and_report_is_persisted(self) -> None:
        source = self.ledger.append(self.evidence())
        calculation = self.ledger.append(
            self.evidence(
                EvidenceType.CALC,
                structured_result={"changed_pixel_count": 2},
                method_and_parameters={"method": "difference", "threshold": 0.75},
                relationships=(
                    EvidenceRelationship(
                        related_evidence_id=source.evidence_id,
                        relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                    ),
                ),
            )
        )
        request = self._request(
            ClaimType.CALCULATION,
            (calculation.evidence_id,),
            processing_parameters={"method": "difference", "threshold": 0.75},
            metric_values={"changed_pixel_count": 2},
        )
        report = self.validator.validate_and_record(request)
        self.assertEqual(report.status, ValidationStatus.PASSED)
        self.assertIsNotNone(report.validation_evidence_id)
        recorded = self.ledger.get(report.validation_evidence_id)
        self.assertEqual(recorded.structured_result["validation_status"], "PASSED")
        audit_types = {
            event.event_type
            for event in self.audit.list_for_investigation(self.investigation_id)
        }
        self.assertIn(AuditEventType.EVIDENCE_VALIDATED, audit_types)

    def test_missing_stale_and_cross_investigation_evidence_fail_closed(self) -> None:
        missing_id = uuid4()
        report = self.validator.validate(
            self._request(ClaimType.OBSERVATION, (missing_id,))
        )
        self.assertEqual(report.status, ValidationStatus.FAILED)
        self.assertIn("EVIDENCE.REFERENCE_NOT_FOUND", {item.code for item in report.findings})

        foreign_id = uuid4()
        self.state.register(
            InvestigationMetadata(
                investigation_id=foreign_id,
                status=InvestigationStatus.CREATED,
                scope=InvestigationScope(
                    title="Foreign source",
                    description="Used to test cross-investigation evidence links.",
                    area_of_interest={
                        "geometry_type": "Point",
                        "coordinates": [30.0, -1.0],
                        "coordinate_reference_system": "EPSG:4326",
                    },
                ),
                created_by="test",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        record = self.ledger.append(self.evidence(investigation_id=foreign_id))
        report = self.validator.validate(
            self._request(ClaimType.OBSERVATION, (record.evidence_id,))
        )
        self.assertIn("EVIDENCE.INVESTIGATION_MISMATCH", {item.code for item in report.findings})

    def test_missing_evidence_and_unverified_records_do_not_support_factual_claims(self) -> None:
        missing = self.ledger.append(
            self.evidence(
                EvidenceType.MISSING,
                status=EvidenceVerificationStatus.MISSING,
            )
        )
        report = self.validator.validate(
            self._request(ClaimType.OBSERVATION, (missing.evidence_id,))
        )
        self.assertIn("EVIDENCE.UNVERIFIED_SUPPORT", {item.code for item in report.findings})

        missing_claim = self.validator.validate(
            self._request(ClaimType.MISSING_RECORD, (missing.evidence_id,))
        )
        self.assertEqual(missing_claim.status, ValidationStatus.PASSED)

    def test_prohibited_absence_causation_and_legal_claims_are_blocked(self) -> None:
        source = self.ledger.append(self.evidence())
        for claim_type in (
            ClaimType.NO_APPROVAL_EXISTS,
            ClaimType.FIRE_CAUSATION,
            ClaimType.LEGAL_CONCLUSION,
        ):
            with self.subTest(claim_type=claim_type):
                report = self.validator.validate(
                    self._request(claim_type, (source.evidence_id,))
                )
                self.assertEqual(report.status, ValidationStatus.FAILED)

    def test_parameter_and_numeric_mismatches_are_reported(self) -> None:
        calculation = self.ledger.append(
            self.evidence(
                EvidenceType.CALC,
                structured_result={"changed_pixel_count": 2},
                method_and_parameters={"method": "difference", "threshold": 0.75},
            )
        )
        request = self._request(
            ClaimType.CALCULATION,
            (calculation.evidence_id,),
            processing_parameters={"method": "different", "threshold": 0.75},
            metric_values={"changed_pixel_count": 3},
        )
        codes = {item.code for item in self.validator.validate(request).findings}
        self.assertIn("CALCULATION.PARAMETERS_MISMATCH", codes)
        self.assertIn("CALCULATION.NUMERICAL_MISMATCH", codes)

    def test_synthetic_workload_cannot_satisfy_real_data_requirement(self) -> None:
        record = self.ledger.append(self.evidence())
        provenance = WorkloadProvenance(
            workload=WorkloadIdentity(
                workload_id=uuid4(),
                name="synthetic-check",
                version="1",
                data_designation=DataDesignation.SYNTHETIC,
            ),
            inputs=(
                WorkloadInputMetadata(
                    input_id=uuid4(),
                    file_name="synthetic.tif",
                    sha256="a" * 64,
                    byte_size=10,
                    media_type="image/tiff",
                    raster=RasterMetadata(
                        crs="EPSG:32643",
                        width=2,
                        height=2,
                        resolution_x=30.0,
                        resolution_y=30.0,
                        resolution_units="metres",
                    ),
                ),
            ),
            environment=ExecutionEnvironment(runtime="python", runtime_version="3.10"),
        )
        claim = MaterialClaim(
            investigation_id=self.investigation_id,
            statement="Synthetic test claim.",
            claim_type=ClaimType.OBSERVATION,
            evidence_ids=(record.evidence_id,),
            workload_ids=(provenance.workload.workload_id,),
        )
        report = self.validator.validate(
            ValidationRequest(
                investigation_id=self.investigation_id,
                claims=(claim,),
                workloads=(provenance,),
                require_real_data=True,
            )
        )
        self.assertIn(
            "WORKLOAD.SYNTHETIC_CANNOT_SATISFY_REAL_DATA",
            {item.code for item in report.findings},
        )

    def test_unrecognized_crs_is_reported_by_runtime_validator(self) -> None:
        report = self.validator.validate(
            ValidationRequest(
                investigation_id=self.investigation_id,
                claims=(
                    MaterialClaim(
                        investigation_id=self.investigation_id,
                        statement="A non-material check.",
                        claim_type=ClaimType.GENERAL,
                        material=False,
                    ),
                ),
                area_of_interest={
                    "geometry_type": "Point",
                    "coordinates": [30.0, -1.0],
                    "coordinate_reference_system": "EPSG:999999",
                },
            )
        )
        self.assertIn("GEOMETRY.INVALID_CRS", {item.code for item in report.findings})

    def test_invalid_nonfinite_resolution_and_unclosed_polygon_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            RasterMetadata(
                crs="EPSG:4326",
                width=2,
                height=2,
                resolution_x=float("inf"),
                resolution_y=1.0,
                resolution_units="degrees",
            )
        with self.assertRaises(ValidationError):
            InvestigationScope(
                title="Unclosed polygon",
                description="The ring must be explicitly closed.",
                area_of_interest={
                    "geometry_type": "Polygon",
                    "coordinates": [0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0],
                    "coordinate_reference_system": "EPSG:4326",
                },
            )
        with self.assertRaisesRegex(ValidationError, "self-intersect"):
            InvestigationScope(
                title="Self-intersecting polygon",
                description="A bow-tie polygon is structurally invalid.",
                area_of_interest={
                    "geometry_type": "Polygon",
                    "coordinates": [0.0, 0.0, 1.0, 1.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0],
                    "coordinate_reference_system": "EPSG:4326",
                },
            )


class IntegratedFoundationTests(unittest.TestCase):
    def test_investigation_evidence_validation_review_approval_and_audit_survive_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "foundation.sqlite3"
            foundation = EarthTraceFoundation(
                path,
                reviewer_authenticator=lambda identity: identity == "authenticated-reviewer",
            )
            investigation = foundation.create_investigation(
                InvestigationCreateInput(
                    scope=InvestigationScope(
                        title="Integrated review",
                        description="Exercise the deterministic EarthTrace foundation lifecycle.",
                        area_of_interest={
                            "geometry_type": "Point",
                            "coordinates": [30.0, -1.0],
                            "coordinate_reference_system": "EPSG:4326",
                        },
                    ),
                    created_by="operator",
                )
            )
            observation = foundation.ledger.append(
                EvidenceRecord(
                    investigation_id=investigation.investigation_id,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Verified test source",
                        source_url="https://example.org/observation",
                        retrieval_timestamp=NOW,
                    ),
                    observation_or_exact_text="A verified test observation.",
                    verification_status=EvidenceVerificationStatus.VERIFIED,
                )
            )
            claim = MaterialClaim(
                investigation_id=investigation.investigation_id,
                statement="A verified observation exists.",
                claim_type=ClaimType.OBSERVATION,
                evidence_ids=(observation.evidence_id,),
            )
            report = foundation.validate(
                ValidationRequest(
                    investigation_id=investigation.investigation_id,
                    claims=(claim,),
                )
            )
            self.assertEqual(report.status, ValidationStatus.PASSED)
            for next_state in (
                InvestigationStatus.PLANNED,
                InvestigationStatus.AWAITING_APPROVAL,
            ):
                current = foundation.state.get(investigation.investigation_id)
                foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=investigation.investigation_id,
                        expected_state=current.investigation.status,
                        expected_version=current.version,
                        next_state=next_state,
                        actor="integration-test",
                        actor_type=AuditActorType.SERVICE,
                        reason="Advance integrated test lifecycle.",
                    )
                )

            action = foundation.approvals.create_action(
                investigation_id=investigation.investigation_id,
                action_type="prepare_records_request",
                canonical_parameters={"authority": "Test Agency", "request_id": "draft-1"},
            )
            approval_time = datetime.now(timezone.utc)
            approval = foundation.approvals.record_reviewer_decision(
                action=action,
                decision=ApprovalDecision.APPROVED,
                reviewer_identity="authenticated-reviewer",
                timestamp=approval_time,
                expires_at=approval_time + timedelta(days=1),
            )
            approval_status = foundation.validator.validate(
                ValidationRequest(
                    investigation_id=investigation.investigation_id,
                    claims=(claim,),
                    approval_checks=(
                        ApprovalCheck(
                            action=action,
                            approval_id=approval.approval_id,
                            checked_at=approval_time + timedelta(seconds=1),
                        ),
                    ),
                )
            )
            self.assertEqual(approval_status.status, ValidationStatus.PASSED)
            current = foundation.state.get(investigation.investigation_id)
            foundation.state.transition(
                InvestigationTransitionRequest(
                    investigation_id=investigation.investigation_id,
                    expected_state=current.investigation.status,
                    expected_version=current.version,
                    next_state=InvestigationStatus.EXECUTING,
                    actor="integration-test",
                    actor_type=AuditActorType.SERVICE,
                    reason="Execute the approved operation.",
                )
            )
            calls = []
            foundation.approvals.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=lambda authorized: calls.append(authorized.action_id),
            )
            self.assertEqual(calls, [action.action_id])
            consumed_approval = foundation.validator.validate(
                ValidationRequest(
                    investigation_id=investigation.investigation_id,
                    claims=(claim,),
                    approval_checks=(
                        ApprovalCheck(
                            action=action,
                            approval_id=approval.approval_id,
                            checked_at=datetime.now(timezone.utc),
                        ),
                    ),
                )
            )
            self.assertIn(
                "APPROVAL.REPLAY_BLOCKED",
                {item.code for item in consumed_approval.findings},
            )

            for next_state in (
                InvestigationStatus.VERIFYING,
                InvestigationStatus.AUDITING,
                InvestigationStatus.AWAITING_HUMAN_REVIEW,
            ):
                current = foundation.state.get(investigation.investigation_id)
                foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=investigation.investigation_id,
                        expected_state=current.investigation.status,
                        expected_version=current.version,
                        next_state=next_state,
                        actor="integration-test",
                        actor_type=AuditActorType.SERVICE,
                        reason="Advance integrated test lifecycle.",
                    )
                )
            human_review = foundation.human_review.record_decision(
                HumanReviewDecision(
                    investigation_id=investigation.investigation_id,
                    reviewer_identity="authenticated-reviewer",
                    decision=HumanReviewOutcome.APPROVED,
                    related_evidence_ids=(report.validation_evidence_id,),
                    comments="Reviewer accepted the validated evidence.",
                )
            )
            current = foundation.state.get(investigation.investigation_id)
            completed = foundation.state.transition(
                InvestigationTransitionRequest(
                    investigation_id=investigation.investigation_id,
                    expected_state=current.investigation.status,
                    expected_version=current.version,
                    next_state=InvestigationStatus.COMPLETED,
                    actor="human-review-service",
                    actor_type=AuditActorType.HUMAN,
                    reason="Validation and human review are recorded.",
                    validation_evidence_id=report.validation_evidence_id,
                    human_review_evidence_id=human_review.evidence_id,
                )
            )
            self.assertEqual(completed.investigation.status, InvestigationStatus.COMPLETED)
            foundation.close()

            restarted = EarthTraceFoundation(
                path,
                reviewer_authenticator=lambda identity: identity == "authenticated-reviewer",
            )
            try:
                restored = restarted.state.get(investigation.investigation_id)
                self.assertEqual(restored.investigation.status, InvestigationStatus.COMPLETED)
                self.assertEqual(len(restored.transition_history), 7)
                event_types = {
                    event.event_type
                    for event in restarted.audit.list_for_investigation(
                        investigation.investigation_id,
                        limit=100,
                    )
                }
                self.assertIn(AuditEventType.INVESTIGATION_CREATED, event_types)
                self.assertIn(AuditEventType.EVIDENCE_VALIDATED, event_types)
                self.assertIn(AuditEventType.HUMAN_APPROVAL, event_types)
                self.assertIn(AuditEventType.ACTION_DISPATCHED, event_types)
            finally:
                restarted.close()


if __name__ == "__main__":
    unittest.main()
