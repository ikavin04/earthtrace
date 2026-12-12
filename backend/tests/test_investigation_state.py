import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from threading import Barrier
from uuid import uuid4

from pydantic import ValidationError

from evidence.ledger import EvidenceLedger, EvidenceLedgerError
from shared.contracts import (
    AuditActorType,
    EvidenceRecord,
    EvidenceType,
    EvidenceVerificationStatus,
    HumanReviewDecision,
    HumanReviewOutcome,
    InvestigationMetadata,
    InvestigationScope,
    InvestigationStatus,
    InvestigationTransitionRecord,
    InvestigationTransitionRequest,
    SourceProvenance,
)
from services.investigation_state import (
    TRANSITIONS,
    InvestigationStateError,
    InvestigationStateMachine,
)
from services.human_review import HumanReviewService
from services.persistence import SQLiteDatabase


NOW = datetime.now(timezone.utc)
VALIDATION_EVIDENCE_ID = uuid4()
HUMAN_REVIEW_EVIDENCE_ID = uuid4()

PATHS_TO_STATE = {
    InvestigationStatus.CREATED: (),
    InvestigationStatus.PLANNED: (InvestigationStatus.PLANNED,),
    InvestigationStatus.AWAITING_APPROVAL: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.AWAITING_APPROVAL,
    ),
    InvestigationStatus.EXECUTING: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.EXECUTING,
    ),
    InvestigationStatus.VERIFYING: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.EXECUTING,
        InvestigationStatus.VERIFYING,
    ),
    InvestigationStatus.AUDITING: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.EXECUTING,
        InvestigationStatus.VERIFYING,
        InvestigationStatus.AUDITING,
    ),
    InvestigationStatus.NEEDS_MORE_EVIDENCE: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.EXECUTING,
        InvestigationStatus.NEEDS_MORE_EVIDENCE,
    ),
    InvestigationStatus.AWAITING_HUMAN_REVIEW: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.EXECUTING,
        InvestigationStatus.VERIFYING,
        InvestigationStatus.AUDITING,
        InvestigationStatus.AWAITING_HUMAN_REVIEW,
    ),
    InvestigationStatus.COMPLETED: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.EXECUTING,
        InvestigationStatus.VERIFYING,
        InvestigationStatus.AUDITING,
        InvestigationStatus.AWAITING_HUMAN_REVIEW,
        InvestigationStatus.COMPLETED,
    ),
    InvestigationStatus.FAILED: (
        InvestigationStatus.PLANNED,
        InvestigationStatus.FAILED,
    ),
    InvestigationStatus.CANCELLED: (InvestigationStatus.CANCELLED,),
}


def new_investigation(investigation_id=None) -> InvestigationMetadata:
    return InvestigationMetadata(
        investigation_id=investigation_id or uuid4(),
        status=InvestigationStatus.CREATED,
        scope=InvestigationScope(
            title="Test investigation",
            description="A bounded investigation used for state-machine tests.",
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


def machine_with_recorded_completion_evidence(*, validation_passed=True) -> InvestigationStateMachine:
    ids = {VALIDATION_EVIDENCE_ID, HUMAN_REVIEW_EVIDENCE_ID}

    def verify_evidence(investigation_id, validation_id, human_id):
        return bool(investigation_id) and validation_passed and validation_id in ids and human_id in ids

    return InvestigationStateMachine(
        completion_evidence_verifier=verify_evidence
    )


def transition(
    machine: InvestigationStateMachine,
    investigation_id,
    next_state: InvestigationStatus,
    *,
    expected_state: InvestigationStatus | None = None,
    expected_version: int | None = None,
    actor_type: AuditActorType = AuditActorType.SERVICE,
    validation_evidence_id=None,
    human_review_evidence_id=None,
    timestamp: datetime | None = None,
):
    if (
        next_state == InvestigationStatus.COMPLETED
        and validation_evidence_id is not None
        and human_review_evidence_id is not None
        and validation_evidence_id != human_review_evidence_id
    ):
        ledger = EvidenceLedger(machine.database)
        for evidence_id, evidence_type, result in (
            (
                validation_evidence_id,
                EvidenceType.TOOL,
                {"validation_status": "PASSED"},
            ),
            (
                human_review_evidence_id,
                EvidenceType.HUMAN,
                {"decision": "APPROVED"},
            ),
        ):
            try:
                ledger.get(evidence_id)
            except EvidenceLedgerError:
                if evidence_type == EvidenceType.HUMAN:
                    HumanReviewService(
                        ledger=ledger,
                        database=machine.database,
                        reviewer_authenticator=lambda _identity: True,
                    ).record_decision(
                        HumanReviewDecision(
                            evidence_id=evidence_id,
                            investigation_id=investigation_id,
                            reviewer_identity="authenticated-test-reviewer",
                            decision=HumanReviewOutcome.APPROVED,
                            timestamp=NOW,
                        )
                    )
                    continue
                ledger.append(
                    EvidenceRecord(
                        evidence_id=evidence_id,
                        investigation_id=investigation_id,
                        evidence_type=evidence_type,
                        provenance=SourceProvenance(
                            source="State-machine test fixture",
                            source_file_reference=f"test-evidence:{evidence_id}",
                            retrieval_timestamp=NOW,
                        ),
                        observation_or_exact_text="Recorded completion evidence.",
                        structured_result=result,
                        verification_status=EvidenceVerificationStatus.VERIFIED,
                    )
                )
    snapshot = machine.get(investigation_id)
    request_values = dict(
        investigation_id=investigation_id,
        expected_state=expected_state or snapshot.investigation.status,
        expected_version=snapshot.version if expected_version is None else expected_version,
        next_state=next_state,
        actor="test-actor",
        actor_type=actor_type,
        reason="test transition",
        validation_evidence_id=validation_evidence_id,
        human_review_evidence_id=human_review_evidence_id,
    )
    if timestamp is not None:
        request_values["timestamp"] = timestamp
    return machine.transition(InvestigationTransitionRequest(**request_values))


def drive_to(
    machine: InvestigationStateMachine,
    investigation_id,
    target: InvestigationStatus,
) -> None:
    for next_state in PATHS_TO_STATE[target]:
        if next_state == InvestigationStatus.COMPLETED:
            transition(
                machine,
                investigation_id,
                next_state,
                validation_evidence_id=VALIDATION_EVIDENCE_ID,
                human_review_evidence_id=HUMAN_REVIEW_EVIDENCE_ID,
            )
        else:
            transition(machine, investigation_id, next_state)


class InvestigationStateMachineTests(unittest.TestCase):
    def test_transition_table_covers_exact_architecture_states(self) -> None:
        self.assertEqual(set(TRANSITIONS), set(InvestigationStatus))
        with self.assertRaises(TypeError):
            TRANSITIONS[InvestigationStatus.CREATED] = frozenset()

    def test_every_defined_transition_is_allowed(self) -> None:
        for source_state, next_states in TRANSITIONS.items():
            for next_state in next_states:
                with self.subTest(source=source_state, target=next_state):
                    machine = machine_with_recorded_completion_evidence()
                    investigation_id = uuid4()
                    machine.register(new_investigation(investigation_id))
                    drive_to(machine, investigation_id, source_state)
                    extra = {}
                    if next_state == InvestigationStatus.COMPLETED:
                        extra = {
                            "validation_evidence_id": VALIDATION_EVIDENCE_ID,
                            "human_review_evidence_id": HUMAN_REVIEW_EVIDENCE_ID,
                        }
                    snapshot = transition(machine, investigation_id, next_state, **extra)
                    self.assertEqual(snapshot.investigation.status, next_state)

    def test_every_undefined_state_pair_is_rejected(self) -> None:
        for source_state, allowed_targets in TRANSITIONS.items():
            for next_state in InvestigationStatus:
                if next_state in allowed_targets:
                    continue
                with self.subTest(source=source_state, target=next_state):
                    machine = machine_with_recorded_completion_evidence()
                    investigation_id = uuid4()
                    machine.register(new_investigation(investigation_id))
                    drive_to(machine, investigation_id, source_state)
                    with self.assertRaises(InvestigationStateError) as raised:
                        transition(machine, investigation_id, next_state)
                    self.assertEqual(
                        raised.exception.error.code,
                        "INVESTIGATION.INVALID_TRANSITION",
                    )

    def test_initial_state_must_be_created_and_duplicate_registration_fails(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation = new_investigation()
        machine.register(investigation)
        with self.assertRaisesRegex(InvestigationStateError, "already registered"):
            machine.register(investigation)
        invalid = investigation.model_copy(update={"status": InvestigationStatus.PLANNED})
        with self.assertRaisesRegex(InvestigationStateError, "must be registered in CREATED"):
            machine.register(invalid)

    def test_registered_metadata_and_returned_snapshots_are_detached(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation = new_investigation()
        investigation_id = investigation.investigation_id
        machine.register(investigation)
        investigation.scope.area_of_interest.coordinates[0] = 100.0
        first_snapshot = machine.get(investigation_id)
        first_snapshot.investigation.scope.area_of_interest.coordinates[0] = 120.0
        second_snapshot = machine.get(investigation_id)
        self.assertEqual(second_snapshot.investigation.scope.area_of_interest.coordinates[0], 30.0)

    def test_direct_agent_transition_to_completed_is_rejected(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        drive_to(machine, investigation_id, InvestigationStatus.AWAITING_HUMAN_REVIEW)
        with self.assertRaises(InvestigationStateError) as raised:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.COMPLETED,
                actor_type=AuditActorType.AGENT,
                validation_evidence_id=VALIDATION_EVIDENCE_ID,
                human_review_evidence_id=HUMAN_REVIEW_EVIDENCE_ID,
            )
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.AGENT_COMPLETION_FORBIDDEN")
        self.assertEqual(
            machine.get(investigation_id).investigation.status,
            InvestigationStatus.AWAITING_HUMAN_REVIEW,
        )

    def test_completion_requires_recorded_successful_validation(self) -> None:
        machine = machine_with_recorded_completion_evidence(validation_passed=False)
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        drive_to(machine, investigation_id, InvestigationStatus.AWAITING_HUMAN_REVIEW)
        with self.assertRaises(InvestigationStateError) as raised:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.COMPLETED,
                validation_evidence_id=VALIDATION_EVIDENCE_ID,
                human_review_evidence_id=HUMAN_REVIEW_EVIDENCE_ID,
            )
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.EVIDENCE_NOT_RECORDED")

    def test_completion_requires_human_review_evidence(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        drive_to(machine, investigation_id, InvestigationStatus.AWAITING_HUMAN_REVIEW)
        with self.assertRaises(InvestigationStateError) as raised:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.COMPLETED,
                validation_evidence_id=VALIDATION_EVIDENCE_ID,
            )
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.HUMAN_REVIEW_REQUIRED")

    def test_completion_requires_distinct_evidence_records(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        drive_to(machine, investigation_id, InvestigationStatus.AWAITING_HUMAN_REVIEW)
        with self.assertRaises(InvestigationStateError) as raised:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.COMPLETED,
                validation_evidence_id=VALIDATION_EVIDENCE_ID,
                human_review_evidence_id=VALIDATION_EVIDENCE_ID,
            )
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.EVIDENCE_TYPES_REQUIRED")

    def test_completion_fails_closed_without_evidence_verifier_or_recorded_evidence(self) -> None:
        for machine, expected_code in (
            (InvestigationStateMachine(), "INVESTIGATION.EVIDENCE_VERIFIER_UNAVAILABLE"),
            (
                InvestigationStateMachine(completion_evidence_verifier=lambda *_: False),
                "INVESTIGATION.EVIDENCE_NOT_RECORDED",
            ),
            (
                InvestigationStateMachine(completion_evidence_verifier=lambda *_: 1),
                "INVESTIGATION.EVIDENCE_NOT_RECORDED",
            ),
        ):
            with self.subTest(expected_code=expected_code):
                investigation_id = uuid4()
                machine.register(new_investigation(investigation_id))
                drive_to(machine, investigation_id, InvestigationStatus.AWAITING_HUMAN_REVIEW)
                with self.assertRaises(InvestigationStateError) as raised:
                    transition(
                        machine,
                        investigation_id,
                        InvestigationStatus.COMPLETED,
                        validation_evidence_id=VALIDATION_EVIDENCE_ID,
                        human_review_evidence_id=HUMAN_REVIEW_EVIDENCE_ID,
                    )
                self.assertEqual(raised.exception.error.code, expected_code)
                self.assertEqual(
                    machine.get(investigation_id).investigation.status,
                    InvestigationStatus.AWAITING_HUMAN_REVIEW,
                )

    def test_stale_state_and_version_are_rejected(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        transition(machine, investigation_id, InvestigationStatus.PLANNED)
        with self.assertRaises(InvestigationStateError) as stale_state:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.EXECUTING,
                expected_state=InvestigationStatus.CREATED,
            )
        self.assertEqual(stale_state.exception.error.code, "INVESTIGATION.STALE_STATE")
        with self.assertRaises(InvestigationStateError) as stale_version:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.EXECUTING,
                expected_version=0,
            )
        self.assertEqual(stale_version.exception.error.code, "INVESTIGATION.STALE_STATE")

    def test_history_records_actor_states_reason_timestamp_and_version(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        timestamp = NOW + timedelta(minutes=1)
        snapshot = transition(
            machine,
            investigation_id,
            InvestigationStatus.PLANNED,
            actor_type=AuditActorType.HUMAN,
            timestamp=timestamp,
        )
        event = snapshot.transition_history[0]
        self.assertEqual(event.actor, "test-actor")
        self.assertEqual(event.actor_type, AuditActorType.HUMAN)
        self.assertEqual(event.previous_state, InvestigationStatus.CREATED)
        self.assertEqual(event.next_state, InvestigationStatus.PLANNED)
        self.assertEqual(event.reason, "test transition")
        self.assertEqual(event.timestamp, timestamp)
        self.assertEqual(event.version, 1)

    def test_naive_transition_timestamp_is_rejected_by_request_contract(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        with self.assertRaises(ValidationError):
            transition(
                machine,
                investigation_id,
                InvestigationStatus.PLANNED,
                timestamp=datetime.now(),
            )
        self.assertEqual(machine.get(investigation_id).version, 0)

    def test_transition_timestamp_cannot_regress(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        with self.assertRaises(InvestigationStateError) as raised:
            transition(
                machine,
                investigation_id,
                InvestigationStatus.PLANNED,
                timestamp=NOW - timedelta(seconds=1),
            )
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.TIMESTAMP_REGRESSION")
        self.assertEqual(machine.get(investigation_id).version, 0)

    def test_two_concurrent_updates_from_same_version_only_commit_one(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        barrier = Barrier(2)

        def attempt(next_state):
            barrier.wait()
            return transition(
                machine,
                investigation_id,
                next_state,
                expected_state=InvestigationStatus.CREATED,
                expected_version=0,
            )

        outcomes = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(attempt, InvestigationStatus.PLANNED),
                pool.submit(attempt, InvestigationStatus.CANCELLED),
            ]
            for future in futures:
                try:
                    outcomes.append(future.result())
                except InvestigationStateError as exc:
                    outcomes.append(exc)
        successes = [outcome for outcome in outcomes if not isinstance(outcome, Exception)]
        failures = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].error.code, "INVESTIGATION.STALE_STATE")
        self.assertEqual(machine.get(investigation_id).version, 1)

    def test_state_registration_is_not_persistent_across_instances(self) -> None:
        first_machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        first_machine.register(new_investigation(investigation_id))
        second_machine = machine_with_recorded_completion_evidence()
        with self.assertRaises(InvestigationStateError) as raised:
            second_machine.get(investigation_id)
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.NOT_FOUND")

    def test_closed_database_read_returns_structured_persistence_error(self) -> None:
        machine = machine_with_recorded_completion_evidence()
        investigation_id = uuid4()
        machine.register(new_investigation(investigation_id))
        machine.database.close()
        with self.assertRaises(InvestigationStateError) as raised:
            machine.get(investigation_id)
        self.assertEqual(raised.exception.error.code, "INVESTIGATION.PERSISTENCE_FAILED")

    def test_file_backed_state_and_transition_history_survive_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "earthtrace.sqlite3"
            first_database = SQLiteDatabase(path)
            first_machine = InvestigationStateMachine(database=first_database)
            investigation_id = uuid4()
            first_machine.register(new_investigation(investigation_id))
            transition(first_machine, investigation_id, InvestigationStatus.PLANNED)
            first_database.close()

            second_database = SQLiteDatabase(path)
            try:
                resumed = InvestigationStateMachine(database=second_database)
                snapshot = resumed.get(investigation_id)
                self.assertEqual(snapshot.investigation.status, InvestigationStatus.PLANNED)
                self.assertEqual(snapshot.version, 1)
                self.assertEqual(len(snapshot.transition_history), 1)
                self.assertEqual(
                    snapshot.transition_history[0].previous_state,
                    InvestigationStatus.CREATED,
                )
            finally:
                second_database.close()

    def test_updates_from_separate_database_instances_use_durable_optimistic_locking(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "earthtrace.sqlite3"
            first_database = SQLiteDatabase(path)
            second_database = SQLiteDatabase(path)
            first_machine = InvestigationStateMachine(database=first_database)
            second_machine = InvestigationStateMachine(database=second_database)
            investigation_id = uuid4()
            first_machine.register(new_investigation(investigation_id))
            barrier = Barrier(2)

            def attempt(machine, next_state):
                barrier.wait()
                try:
                    return transition(
                        machine,
                        investigation_id,
                        next_state,
                        expected_state=InvestigationStatus.CREATED,
                        expected_version=0,
                    )
                except InvestigationStateError as exc:
                    return exc

            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    outcomes = list(
                        pool.map(
                            lambda args: attempt(*args),
                            (
                                (first_machine, InvestigationStatus.PLANNED),
                                (second_machine, InvestigationStatus.CANCELLED),
                            ),
                        )
                    )
                successes = [item for item in outcomes if not isinstance(item, Exception)]
                failures = [item for item in outcomes if isinstance(item, Exception)]
                self.assertEqual(len(successes), 1)
                self.assertEqual(len(failures), 1)
                self.assertEqual(failures[0].error.code, "INVESTIGATION.STALE_STATE")
            finally:
                first_database.close()
                second_database.close()

    def test_transition_contract_rejects_naive_record_timestamps(self) -> None:
        with self.assertRaises(ValidationError):
            # The service builds these records only after checking awareness;
            # this directly protects the immutable contract boundary too.
            InvestigationTransitionRecord(
                investigation_id=uuid4(),
                actor="agent",
                actor_type=AuditActorType.AGENT,
                timestamp=datetime.now(),
                previous_state=InvestigationStatus.CREATED,
                next_state=InvestigationStatus.PLANNED,
                reason="invalid timestamp",
                version=1,
            )

    def test_transition_request_rejects_unexpected_fields_and_non_enum_states(self) -> None:
        investigation_id = uuid4()
        with self.assertRaises(ValidationError):
            InvestigationTransitionRequest(
                investigation_id=investigation_id,
                expected_state=InvestigationStatus.CREATED,
                expected_version=0,
                next_state="PLANNED",
                actor="test",
                actor_type=AuditActorType.SERVICE,
                reason="must use typed enum",
            )
        with self.assertRaises(ValidationError):
            InvestigationTransitionRequest(
                investigation_id=investigation_id,
                expected_state=InvestigationStatus.CREATED,
                expected_version=0,
                next_state=InvestigationStatus.PLANNED,
                actor="test",
                actor_type=AuditActorType.SERVICE,
                reason="unexpected key must fail",
                override=True,
            )


if __name__ == "__main__":
    unittest.main()
