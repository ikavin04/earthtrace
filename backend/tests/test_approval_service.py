import sqlite3
import threading
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from shared.contracts import (
    ApprovalContract,
    ApprovalDecision,
    CanonicalAction,
    InvestigationMetadata,
    InvestigationScope,
    InvestigationStatus,
)
from services.approval import ApprovalServiceError, ApprovalVerificationService
from services.audit import AuditEventService
from services.investigation_state import InvestigationStateMachine
from services.persistence import SQLiteDatabase


NOW = datetime.now(timezone.utc)


def new_service(database: SQLiteDatabase | None = None) -> ApprovalVerificationService:
    return ApprovalVerificationService(
        database=database,
        reviewer_authenticator=lambda _identity: True,
    )


def create_action(
    service: ApprovalVerificationService,
    *,
    investigation_id=None,
    action_id=None,
    parameters=None,
) -> CanonicalAction:
    selected_investigation_id = investigation_id or uuid4()
    with service.database.transaction(write=False) as connection:
        exists = connection.execute(
            "SELECT 1 FROM investigations WHERE investigation_id = ?",
            (str(selected_investigation_id),),
        ).fetchone()
    if exists is None:
        now = datetime.now(timezone.utc)
        InvestigationStateMachine(database=service.database).register(
            InvestigationMetadata(
                investigation_id=selected_investigation_id,
                status=InvestigationStatus.CREATED,
                scope=InvestigationScope(
                    title="Approval test",
                    description="A bounded investigation used for approval tests.",
                    area_of_interest={
                        "geometry_type": "Point",
                        "coordinates": [30.0, -1.0],
                        "coordinate_reference_system": "EPSG:4326",
                    },
                ),
                created_by="test",
                created_at=now,
                updated_at=now,
            )
        )
    return service.create_action(
        investigation_id=selected_investigation_id,
        action_id=action_id,
        action_type="prepare_records_request",
        canonical_parameters=parameters or {"authority": "Agency", "documents": ["permit", "map"]},
    )


def record_approval(
    service: ApprovalVerificationService,
    action: CanonicalAction,
    *,
    decision=ApprovalDecision.APPROVED,
    expires_at=None,
    timestamp=None,
):
    return service.record_reviewer_decision(
        action=action,
        decision=decision,
        reviewer_identity="authenticated-reviewer",
        timestamp=timestamp or NOW,
        expires_at=expires_at or NOW + timedelta(hours=1),
    )


class ApprovalVerificationServiceTests(unittest.TestCase):
    def test_canonical_hash_is_reproducible_and_parameter_order_independent(self) -> None:
        left = {"z": [1, {"b": True, "a": None}], "a": "x"}
        right = {"a": "x", "z": [1, {"a": None, "b": True}]}
        self.assertEqual(
            ApprovalVerificationService.calculate_action_hash(left, action_type="submit"),
            ApprovalVerificationService.calculate_action_hash(right, action_type="submit"),
        )
        self.assertEqual(
            ApprovalVerificationService.canonicalize_parameters(left),
            ApprovalVerificationService.canonicalize_parameters(right),
        )

    def test_non_json_and_non_finite_action_parameters_are_rejected(self) -> None:
        for parameters in ({"number": float("nan")}, {"set": {1, 2}}):
            with self.subTest(parameters=parameters):
                with self.assertRaises(ValueError):
                    ApprovalVerificationService.calculate_action_hash(parameters, action_type="submit")
        with self.assertRaises(ValueError):
            ApprovalVerificationService.calculate_action_hash(
                {"nested": {"api_key": "must-not-be-persisted"}},
                action_type="submit",
            )

    def test_reviewer_authentication_is_required_and_denials_are_audited(self) -> None:
        for authenticator, expected_code in (
            (None, "APPROVAL.AUTHENTICATOR_UNAVAILABLE"),
            (lambda _identity: False, "APPROVAL.REVIEWER_UNAUTHENTICATED"),
        ):
            with self.subTest(expected_code=expected_code):
                service = ApprovalVerificationService(reviewer_authenticator=authenticator)
                action = create_action(service)
                with self.assertRaises(ApprovalServiceError) as raised:
                    record_approval(service, action)
                self.assertEqual(raised.exception.error.code, expected_code)
                with service.database.transaction(write=False) as connection:
                    count = connection.execute(
                        "SELECT COUNT(*) FROM approvals"
                    ).fetchone()[0]
                    security_event = connection.execute(
                        "SELECT event_type FROM audit_events WHERE investigation_id = ? "
                        "ORDER BY sequence DESC LIMIT 1",
                        (str(action.investigation_id),),
                    ).fetchone()
                self.assertEqual(count, 0)
                self.assertEqual(security_event["event_type"], "SECURITY_DECISION")
                service.database.close()

    def test_parameter_modification_invalidates_prior_approval(self) -> None:
        service = new_service()
        investigation_id = uuid4()
        action_id = uuid4()
        original = create_action(service, investigation_id=investigation_id, action_id=action_id)
        approval = record_approval(service, original)
        modified = create_action(
            service,
            investigation_id=investigation_id,
            action_id=action_id,
            parameters={"authority": "Different Agency", "documents": ["permit", "map"]},
        )
        dispatched = []
        with self.assertRaises(ApprovalServiceError) as raised:
            service.dispatch_approved_action(
                action=modified,
                approval_id=approval.approval_id,
                dispatcher=dispatched.append,
                now=NOW + timedelta(minutes=1),
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.PARAMETERS_CHANGED")
        self.assertEqual(dispatched, [])

    def test_action_type_modification_invalidates_prior_approval(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        changed_action = action.model_copy(update={"action_type": "submit_records_request"})
        with self.assertRaises(ApprovalServiceError) as raised:
            service.dispatch_approved_action(
                action=changed_action,
                approval_id=approval.approval_id,
                dispatcher=lambda _: self.fail("changed action type was dispatched"),
                now=NOW + timedelta(minutes=1),
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.ACTION_HASH_MISMATCH")

    def test_expired_approval_is_rejected_at_exact_expiry_boundary(self) -> None:
        service = new_service()
        action = create_action(service)
        expiry = NOW + timedelta(minutes=10)
        approval = record_approval(service, action, expires_at=expiry)
        called = []
        with self.assertRaises(ApprovalServiceError) as raised:
            service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=called.append,
                now=expiry,
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.EXPIRED")
        self.assertEqual(called, [])

    def test_rejected_decision_never_dispatches(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action, decision=ApprovalDecision.REJECTED)
        dispatched = []
        with self.assertRaises(ApprovalServiceError) as raised:
            service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=dispatched.append,
                now=NOW + timedelta(minutes=1),
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.REJECTED")
        self.assertEqual(dispatched, [])

    def test_later_rejection_supersedes_an_earlier_approval(self) -> None:
        service = new_service()
        action = create_action(service)
        earlier_approval = record_approval(service, action)
        rejection = record_approval(
            service,
            action,
            decision=ApprovalDecision.REJECTED,
            timestamp=NOW + timedelta(seconds=1),
        )
        dispatched = []

        for approval_id, expected_code in (
            (earlier_approval.approval_id, "APPROVAL.SUPERSEDED"),
            (rejection.approval_id, "APPROVAL.REJECTED"),
        ):
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(ApprovalServiceError) as raised:
                    service.dispatch_approved_action(
                        action=action,
                        approval_id=approval_id,
                        dispatcher=dispatched.append,
                        now=NOW + timedelta(minutes=1),
                    )
                self.assertEqual(raised.exception.error.code, expected_code)
        self.assertEqual(dispatched, [])

        final_approval = record_approval(
            service,
            action,
            timestamp=NOW + timedelta(seconds=2),
        )
        service.dispatch_approved_action(
            action=action,
            approval_id=final_approval.approval_id,
            dispatcher=dispatched.append,
            now=NOW + timedelta(minutes=1),
        )
        self.assertEqual(len(dispatched), 1)

    def test_approval_records_are_append_only_in_sqlite(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        with service.database.transaction() as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "UPDATE approvals SET decision = 'REJECTED' WHERE approval_id = ?",
                    (str(approval.approval_id),),
                )
        with service.database.transaction() as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "DELETE FROM approvals WHERE approval_id = ?",
                    (str(approval.approval_id),),
                )

    def test_investigation_and_action_identity_mismatches_are_rejected(self) -> None:
        for mismatch in ("investigation", "action"):
            with self.subTest(mismatch=mismatch):
                service = new_service()
                investigation_id = uuid4()
                action_id = uuid4()
                original = create_action(
                    service,
                    investigation_id=investigation_id,
                    action_id=action_id,
                )
                approval = record_approval(service, original)
                changed = create_action(
                    service,
                    investigation_id=uuid4() if mismatch == "investigation" else investigation_id,
                    action_id=uuid4() if mismatch == "action" else action_id,
                )
                with self.assertRaises(ApprovalServiceError) as raised:
                    service.dispatch_approved_action(
                        action=changed,
                        approval_id=approval.approval_id,
                        dispatcher=lambda _: self.fail("mismatched action was dispatched"),
                        now=NOW + timedelta(minutes=1),
                    )
                expected = (
                    "APPROVAL.INVESTIGATION_MISMATCH"
                    if mismatch == "investigation"
                    else "APPROVAL.ACTION_MISMATCH"
                )
                self.assertEqual(raised.exception.error.code, expected)

    def test_caller_supplied_action_hash_is_recomputed_and_rejected(self) -> None:
        service = new_service()
        action = create_action(service)
        manipulated = action.model_copy(update={"action_hash": "0" * 64})
        with self.assertRaises(ApprovalServiceError) as raised:
            service.record_reviewer_decision(
                action=manipulated,
                decision=ApprovalDecision.APPROVED,
                reviewer_identity="reviewer",
                timestamp=NOW,
                expires_at=NOW + timedelta(hours=1),
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.ACTION_HASH_MISMATCH")

    def test_mutated_nested_parameters_are_detected_before_dispatch(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        action.canonical_parameters["documents"].append("new-document")
        called = []
        with self.assertRaises(ApprovalServiceError) as raised:
            service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=called.append,
                now=NOW + timedelta(minutes=1),
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.ACTION_HASH_MISMATCH")
        self.assertEqual(called, [])

    def test_standalone_pydantic_approval_object_is_not_authorization(self) -> None:
        service = new_service()
        action = create_action(service)
        forged = ApprovalContract(
            approval_id=uuid4(),
            investigation_id=action.investigation_id,
            action_id=action.action_id,
            action_hash=action.action_hash,
            decision=ApprovalDecision.APPROVED,
            reviewer_identity="unverified",
            timestamp=NOW,
            expires_at=NOW + timedelta(hours=1),
        )
        called = []
        with self.assertRaises(ApprovalServiceError) as raised:
            service.dispatch_approved_action(
                action=action,
                approval_id=forged.approval_id,
                dispatcher=called.append,
                now=NOW + timedelta(minutes=1),
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.NOT_REGISTERED")
        self.assertEqual(called, [])

    def test_approval_and_replay_protection_persist_across_service_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "earthtrace.sqlite3"
            issuing_database = SQLiteDatabase(path)
            issuing_service = new_service(issuing_database)
            action = create_action(issuing_service)
            approval = record_approval(issuing_service, action)
            issuing_database.close()

            resumed_database = SQLiteDatabase(path)
            resumed_service = new_service(resumed_database)
            calls = []
            resumed_service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=lambda authorized: calls.append(authorized.action_id),
                now=NOW + timedelta(minutes=1),
            )
            replay_database = SQLiteDatabase(path)
            replay_service = new_service(replay_database)
            with self.assertRaises(ApprovalServiceError) as raised:
                replay_service.dispatch_approved_action(
                    action=action,
                    approval_id=approval.approval_id,
                    dispatcher=lambda _: self.fail("persisted action must not replay"),
                    now=NOW + timedelta(minutes=2),
                )
            self.assertEqual(raised.exception.error.code, "APPROVAL.REPLAY_BLOCKED")
            self.assertEqual(calls, [action.action_id])
            resumed_database.close()
            replay_database.close()

    def test_separate_service_instances_cannot_dispatch_same_action_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "earthtrace.sqlite3"
            issuing_database = SQLiteDatabase(path)
            issuing_service = new_service(issuing_database)
            action = create_action(issuing_service)
            approval = record_approval(issuing_service, action)
            first_database = SQLiteDatabase(path)
            second_database = SQLiteDatabase(path)
            first_service = new_service(first_database)
            second_service = new_service(second_database)
            barrier = threading.Barrier(2)
            calls = []

            def attempt(service):
                barrier.wait()
                try:
                    return service.dispatch_approved_action(
                        action=action,
                        approval_id=approval.approval_id,
                        dispatcher=lambda authorized: calls.append(authorized.action_id),
                        now=NOW + timedelta(minutes=1),
                    )
                except ApprovalServiceError as exc:
                    return exc

            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    outcomes = list(pool.map(attempt, (first_service, second_service)))
                errors = [item for item in outcomes if isinstance(item, ApprovalServiceError)]
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(errors), 1)
                self.assertEqual(errors[0].error.code, "APPROVAL.REPLAY_BLOCKED")
            finally:
                issuing_database.close()
                first_database.close()
                second_database.close()

    def test_interrupted_dispatch_is_recovered_as_unknown_and_stays_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "earthtrace.sqlite3"
            database = SQLiteDatabase(path)
            service = new_service(database)
            action = create_action(service)
            approval = record_approval(service, action)

            def simulate_process_loss(_authorized):
                database.close()
                return "external operation may have completed"

            with self.assertRaises(ApprovalServiceError) as outcome_failure:
                service.dispatch_approved_action(
                    action=action,
                    approval_id=approval.approval_id,
                    dispatcher=simulate_process_loss,
                    now=NOW + timedelta(minutes=1),
                )
            self.assertEqual(
                outcome_failure.exception.error.code,
                "APPROVAL.OUTCOME_PERSISTENCE_FAILED",
            )

            restarted_database = SQLiteDatabase(path)
            restarted_service = new_service(restarted_database)
            self.assertEqual(restarted_service.recover_interrupted_dispatches(), 1)
            with restarted_database.transaction(write=False) as connection:
                row = connection.execute(
                    "SELECT status FROM action_executions WHERE action_id = ?",
                    (str(action.action_id),),
                ).fetchone()
            self.assertEqual(row["status"], "UNKNOWN")
            with self.assertRaises(ApprovalServiceError) as replay:
                restarted_service.dispatch_approved_action(
                    action=action,
                    approval_id=approval.approval_id,
                    dispatcher=lambda _: self.fail("uncertain action cannot be replayed"),
                    now=NOW + timedelta(minutes=2),
                )
            self.assertEqual(replay.exception.error.code, "APPROVAL.REPLAY_BLOCKED")
            restarted_database.close()

    def test_duplicate_attempts_and_duplicate_approvals_are_blocked(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        dispatches = []
        service.dispatch_approved_action(
            action=action,
            approval_id=approval.approval_id,
            dispatcher=lambda authorized: dispatches.append(authorized.action_id),
            now=NOW + timedelta(minutes=1),
        )
        second_approval = record_approval(service, action)
        for approval_id in (approval.approval_id, second_approval.approval_id):
            with self.subTest(approval_id=approval_id):
                with self.assertRaises(ApprovalServiceError) as raised:
                    service.dispatch_approved_action(
                        action=action,
                        approval_id=approval_id,
                        dispatcher=lambda _: self.fail("duplicate action was dispatched"),
                        now=NOW + timedelta(minutes=2),
                    )
                self.assertEqual(raised.exception.error.code, "APPROVAL.REPLAY_BLOCKED")
        self.assertEqual(dispatches, [action.action_id])

    def test_concurrent_dispatch_attempts_are_at_most_once_in_process(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        barrier = threading.Barrier(2)
        calls = []

        def attempt():
            barrier.wait()
            try:
                return service.dispatch_approved_action(
                    action=action,
                    approval_id=approval.approval_id,
                    dispatcher=lambda authorized: calls.append(authorized.action_id),
                    now=NOW + timedelta(minutes=1),
                )
            except ApprovalServiceError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual(len(calls), 1)
        errors = [outcome for outcome in outcomes if isinstance(outcome, ApprovalServiceError)]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error.code, "APPROVAL.REPLAY_BLOCKED")

    def test_dispatch_verification_is_immediately_before_callback(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        observed = []
        result = service.dispatch_approved_action(
            action=action,
            approval_id=approval.approval_id,
            dispatcher=lambda authorized: observed.append(
                (authorized.action_hash, authorized.canonical_parameters["authority"])
            ) or "dispatched",
            now=NOW + timedelta(minutes=1),
        )
        self.assertEqual(result, "dispatched")
        self.assertEqual(observed, [(action.action_hash, "Agency")])

    def test_dispatch_uses_detached_parameters_from_the_verified_snapshot(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        observed = []

        def mutate_original_and_capture(authorized_action):
            action.canonical_parameters["authority"] = "Changed after verification"
            observed.append(authorized_action.canonical_parameters["authority"])

        service.dispatch_approved_action(
            action=action,
            approval_id=approval.approval_id,
            dispatcher=mutate_original_and_capture,
            now=NOW + timedelta(minutes=1),
        )
        self.assertEqual(observed, ["Agency"])

    def test_dispatch_failure_consumes_authorization_fail_closed(self) -> None:
        service = new_service()
        action = create_action(service)
        approval = record_approval(service, action)
        with self.assertRaises(ApprovalServiceError) as failed:
            service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=lambda _: (_ for _ in ()).throw(RuntimeError("private failure detail")),
                now=NOW + timedelta(minutes=1),
            )
        self.assertEqual(failed.exception.error.code, "APPROVAL.DISPATCH_FAILED")
        self.assertNotIn("private failure detail", str(failed.exception.error))
        events = AuditEventService(service.database).list_for_investigation(action.investigation_id)
        event_types = [event.event_type.value for event in events]
        self.assertIn("AUTHORIZATION_CONSUMED", event_types)
        self.assertIn("ACTION_DISPATCH_FAILED", event_types)
        self.assertIn("ACTION_OUTCOME_UNKNOWN", event_types)
        with service.database.transaction(write=False) as connection:
            execution = connection.execute(
                "SELECT status, error_code FROM action_executions WHERE action_id = ?",
                (str(action.action_id),),
            ).fetchone()
        self.assertEqual(execution["status"], "UNKNOWN")
        self.assertEqual(execution["error_code"], "APPROVAL.DISPATCH_FAILED")
        with self.assertRaises(ApprovalServiceError) as replay:
            service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=lambda _: self.fail("failed action must not replay"),
                now=NOW + timedelta(minutes=2),
            )
        self.assertEqual(replay.exception.error.code, "APPROVAL.REPLAY_BLOCKED")

    def test_naive_and_future_approval_timestamps_are_rejected(self) -> None:
        service = new_service()
        action = create_action(service)
        with self.assertRaises(ApprovalServiceError) as naive:
            record_approval(
                service,
                action,
                timestamp=datetime.now(),
                expires_at=NOW + timedelta(hours=1),
            )
        self.assertEqual(naive.exception.error.code, "APPROVAL.INVALID_TIMESTAMP")

        approval = record_approval(
            service,
            action,
            timestamp=NOW + timedelta(hours=1),
            expires_at=NOW + timedelta(hours=2),
        )
        with self.assertRaises(ApprovalServiceError) as future:
            service.dispatch_approved_action(
                action=action,
                approval_id=approval.approval_id,
                dispatcher=lambda _: self.fail("future approval must not dispatch"),
                now=NOW,
            )
        self.assertEqual(future.exception.error.code, "APPROVAL.NOT_YET_VALID")

    def test_expiry_before_approval_timestamp_is_invalid(self) -> None:
        service = new_service()
        action = create_action(service)
        with self.assertRaises(ApprovalServiceError) as raised:
            record_approval(
                service,
                action,
                timestamp=NOW,
                expires_at=NOW,
            )
        self.assertEqual(raised.exception.error.code, "APPROVAL.INVALID_DECISION_RECORD")


if __name__ == "__main__":
    unittest.main()
