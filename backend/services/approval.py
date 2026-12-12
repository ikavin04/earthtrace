"""SQLite-backed approval verification and at-most-once action dispatch."""

import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TypeVar
from uuid import UUID, uuid4

from pydantic import JsonValue, TypeAdapter, ValidationError

from shared.contracts import (
    ApprovalContract,
    ApprovalDecision,
    AuditActorType,
    AuditEvent,
    AuditEventType,
    CanonicalAction,
    StandardError,
)

from .audit import AuditEventError, AuditEventService
from .persistence import PersistenceError, SQLiteDatabase


_PARAMETERS_ADAPTER = TypeAdapter(dict[str, JsonValue])
_SENSITIVE_PARAMETER_KEY = re.compile(
    r"(?:secret|password|credential|api[_-]?key|access[_-]?token|authorization(?:[_-]header)?)$",
    re.IGNORECASE,
)
_ResultT = TypeVar("_ResultT")


class ApprovalServiceError(RuntimeError):
    """Structured approval, authorization, or dispatch error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        investigation_id: UUID | None,
        details: dict[str, str | int | bool] | None = None,
    ) -> None:
        self.error = StandardError(
            code=code,
            message=message,
            retryable=False,
            component="approval",
            investigation_id=investigation_id,
            details=details or {},
        )
        super().__init__(message)


class ApprovalVerificationService:
    """Persist approvals and consume authorization before protected dispatch.

    Reviewer authentication is the responsibility of the trusted API boundary.
    A durable ``DISPATCHING`` record blocks retries across instances/restarts.
    Because SQLite cannot atomically commit with an arbitrary external side
    effect, a crash during dispatch leaves an unknown outcome and requires
    operator reconciliation; exactly-once external execution is not promised.
    """

    def __init__(
        self,
        *,
        database: SQLiteDatabase | None = None,
        reviewer_authenticator: Callable[[str], bool] | None = None,
    ) -> None:
        self.database = database or SQLiteDatabase(":memory:")
        self._reviewer_authenticator = reviewer_authenticator
        self._lock = threading.RLock()

    @staticmethod
    def canonicalize_parameters(parameters: dict[str, JsonValue]) -> str:
        """Return deterministic JSON for safe JSON-compatible action parameters."""
        try:
            validated = _PARAMETERS_ADAPTER.validate_python(parameters, strict=True)
            ApprovalVerificationService._reject_sensitive_parameter_keys(validated)
            return json.dumps(
                validated,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        except (ValidationError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "Action parameters must be finite JSON-compatible values without secret fields."
            ) from exc

    @classmethod
    def calculate_action_hash(
        cls,
        parameters: dict[str, JsonValue],
        *,
        action_type: str,
    ) -> str:
        if not isinstance(action_type, str) or not action_type.strip():
            raise ValueError("action_type must not be empty.")
        canonical = cls.canonicalize_parameters(parameters)
        return cls._hash_canonical_action(canonical, action_type)

    @staticmethod
    def _hash_canonical_action(canonical_parameters: str, action_type: str) -> str:
        if not isinstance(action_type, str) or not action_type.strip():
            raise ValueError("action_type must not be empty.")
        canonical_action = json.dumps(
            {
                "action_type": action_type,
                "parameters": json.loads(canonical_parameters),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return hashlib.sha256(canonical_action.encode("utf-8")).hexdigest()

    @staticmethod
    def _reject_sensitive_parameter_keys(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if _SENSITIVE_PARAMETER_KEY.search(key):
                    raise ValueError("Secret-bearing action parameters are not permitted.")
                ApprovalVerificationService._reject_sensitive_parameter_keys(item)
        elif isinstance(value, list):
            for item in value:
                ApprovalVerificationService._reject_sensitive_parameter_keys(item)

    @classmethod
    def create_action(
        cls,
        *,
        investigation_id: UUID,
        action_type: str,
        canonical_parameters: dict[str, JsonValue],
        action_id: UUID | None = None,
    ) -> CanonicalAction:
        canonical = cls.canonicalize_parameters(canonical_parameters)
        detached_parameters = json.loads(canonical)
        action_hash = cls.calculate_action_hash(
            detached_parameters,
            action_type=action_type,
        )
        return CanonicalAction(
            action_id=action_id or uuid4(),
            investigation_id=investigation_id,
            action_type=action_type,
            canonical_parameters=detached_parameters,
            action_hash=action_hash,
        )

    def record_reviewer_decision(
        self,
        *,
        action: CanonicalAction,
        decision: ApprovalDecision,
        reviewer_identity: str,
        expires_at: datetime,
        timestamp: datetime | None = None,
    ) -> ApprovalContract:
        """Register a decision only after the caller has authenticated its reviewer."""
        action_snapshot, actual_hash = self._validated_action_snapshot(action)
        self._authenticate_reviewer(
            reviewer_identity,
            investigation_id=action_snapshot.investigation_id,
            action_id=action_snapshot.action_id,
        )
        decision_time = timestamp or datetime.now(timezone.utc)
        self._require_aware_utc(
            decision_time,
            investigation_id=action_snapshot.investigation_id,
            field_name="timestamp",
        )
        self._require_aware_utc(
            expires_at,
            investigation_id=action_snapshot.investigation_id,
            field_name="expires_at",
        )
        try:
            approval = ApprovalContract(
                approval_id=uuid4(),
                investigation_id=action_snapshot.investigation_id,
                action_id=action_snapshot.action_id,
                action_hash=actual_hash,
                decision=decision,
                reviewer_identity=reviewer_identity,
                timestamp=decision_time,
                expires_at=expires_at,
            )
        except ValidationError as exc:
            raise ApprovalServiceError(
                "APPROVAL.INVALID_DECISION_RECORD",
                "The reviewer decision does not satisfy the approval contract.",
                investigation_id=action_snapshot.investigation_id,
            ) from exc

        try:
            with self.database.transaction() as connection:
                if connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(approval.investigation_id),),
                ).fetchone() is None:
                    raise ApprovalServiceError(
                        "APPROVAL.INVESTIGATION_NOT_FOUND",
                        "An approval cannot be recorded for an unknown investigation.",
                        investigation_id=approval.investigation_id,
                    )
                connection.execute(
                    """
                    INSERT INTO approvals (
                        approval_id, investigation_id, action_id, action_hash, action_type,
                        canonical_parameters_json, decision, reviewer_identity, timestamp, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(approval.approval_id),
                        str(approval.investigation_id),
                        str(approval.action_id),
                        approval.action_hash,
                        action_snapshot.action_type,
                        self.canonicalize_parameters(action_snapshot.canonical_parameters),
                        approval.decision.value,
                        approval.reviewer_identity,
                        approval.timestamp.isoformat(),
                        approval.expires_at.isoformat(),
                    ),
                )
                event_type = (
                    AuditEventType.HUMAN_APPROVAL
                    if decision == ApprovalDecision.APPROVED
                    else AuditEventType.HUMAN_REJECTION
                )
                AuditEventService.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=approval.investigation_id,
                        actor=approval.reviewer_identity,
                        actor_type=AuditActorType.HUMAN,
                        event_type=event_type,
                        timestamp=approval.timestamp,
                        action_id=approval.action_id,
                        details={
                            "approval_id": str(approval.approval_id),
                            "action_hash": approval.action_hash,
                            "decision": approval.decision.value,
                            "expires_at": approval.expires_at.isoformat(),
                        },
                    ),
                )
                AuditEventService.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=approval.investigation_id,
                        actor="approval_service",
                        actor_type=AuditActorType.SERVICE,
                        event_type=(
                            AuditEventType.APPROVAL_CREATED
                            if decision == ApprovalDecision.APPROVED
                            else AuditEventType.APPROVAL_REJECTED
                        ),
                        timestamp=approval.timestamp,
                        action_id=approval.action_id,
                        details={
                            "approval_id": str(approval.approval_id),
                            "action_hash": approval.action_hash,
                            "decision": approval.decision.value,
                        },
                    ),
                )
        except ApprovalServiceError:
            raise
        except (sqlite3.IntegrityError, PersistenceError, AuditEventError) as exc:
            raise ApprovalServiceError(
                "APPROVAL.PERSISTENCE_FAILED",
                "The reviewer decision could not be durably recorded.",
                investigation_id=action_snapshot.investigation_id,
            ) from exc
        return approval

    def _authenticate_reviewer(
        self,
        reviewer_identity: str,
        *,
        investigation_id: UUID,
        action_id: UUID,
    ) -> None:
        reason_code = "AUTHENTICATOR_UNAVAILABLE"
        authenticated = False
        if self._reviewer_authenticator is not None:
            try:
                authenticated = self._reviewer_authenticator(reviewer_identity) is True
                reason_code = "IDENTITY_REJECTED"
            except Exception:
                reason_code = "AUTHENTICATOR_ERROR"
        if authenticated:
            return
        try:
            with self.database.transaction() as connection:
                exists = connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(investigation_id),),
                ).fetchone()
                if exists is not None:
                    AuditEventService.append_in_transaction(
                        connection,
                        AuditEvent(
                            event_id=uuid4(),
                            investigation_id=investigation_id,
                            actor="approval_service",
                            actor_type=AuditActorType.SYSTEM,
                            event_type=AuditEventType.SECURITY_DECISION,
                            timestamp=datetime.now(timezone.utc),
                            action_id=action_id,
                            details={
                                "decision": "DENIED",
                                "reason_code": reason_code,
                            },
                        ),
                    )
        except (sqlite3.Error, PersistenceError, AuditEventError) as exc:
            raise ApprovalServiceError(
                "APPROVAL.SECURITY_AUDIT_FAILED",
                "Reviewer authentication failed and the denial could not be audited.",
                investigation_id=investigation_id,
            ) from exc
        code = (
            "APPROVAL.AUTHENTICATOR_UNAVAILABLE"
            if self._reviewer_authenticator is None
            else "APPROVAL.REVIEWER_UNAUTHENTICATED"
        )
        message = (
            "Reviewer identity cannot be verified; no approval was recorded."
            if self._reviewer_authenticator is None
            else "Reviewer identity is not authenticated; no approval was recorded."
        )
        raise ApprovalServiceError(code, message, investigation_id=investigation_id)

    def dispatch_approved_action(
        self,
        *,
        action: CanonicalAction,
        approval_id: UUID,
        dispatcher: Callable[[CanonicalAction], _ResultT],
        now: datetime | None = None,
    ) -> _ResultT:
        """Verify immediately before dispatch and durably reserve one attempt."""
        current_time = now or datetime.now(timezone.utc)
        self._require_aware_utc(
            current_time,
            investigation_id=action.investigation_id,
            field_name="now",
        )
        current_time = current_time.astimezone(timezone.utc)
        action_snapshot, actual_hash = self._validated_action_snapshot(action)
        with self._lock:
            try:
                with self.database.transaction() as connection:
                    prior_execution = connection.execute(
                        "SELECT 1 FROM action_executions "
                        "WHERE investigation_id = ? AND action_id = ?",
                        (
                            str(action_snapshot.investigation_id),
                            str(action_snapshot.action_id),
                        ),
                    ).fetchone()
                    if prior_execution is not None:
                        raise ApprovalServiceError(
                            "APPROVAL.REPLAY_BLOCKED",
                            "This approved action has already been consumed or attempted.",
                            investigation_id=action_snapshot.investigation_id,
                        )
                    approval = self._load_and_validate_approval(
                        action_snapshot=action_snapshot,
                        actual_hash=actual_hash,
                        approval_id=approval_id,
                        current_time=current_time,
                        connection=connection,
                    )
                    connection.execute(
                        """
                        INSERT INTO action_executions (
                            investigation_id, action_id, action_hash, approval_id,
                            status, started_at
                        ) VALUES (?, ?, ?, ?, 'DISPATCHING', ?)
                        """,
                        (
                            str(action_snapshot.investigation_id),
                            str(action_snapshot.action_id),
                            actual_hash,
                            str(approval.approval_id),
                            current_time.isoformat(),
                        ),
                    )
                    AuditEventService.append_in_transaction(
                        connection,
                        AuditEvent(
                            event_id=uuid4(),
                            investigation_id=action_snapshot.investigation_id,
                            actor="approval_service",
                            actor_type=AuditActorType.SERVICE,
                            event_type=AuditEventType.AUTHORIZATION_CONSUMED,
                            timestamp=current_time,
                            action_id=action_snapshot.action_id,
                            details={
                                "approval_id": str(approval.approval_id),
                                "action_hash": actual_hash,
                                "execution_status": "DISPATCHING",
                            },
                        ),
                    )
            except ApprovalServiceError:
                raise
            except sqlite3.IntegrityError as exc:
                raise ApprovalServiceError(
                    "APPROVAL.REPLAY_BLOCKED",
                    "This action already has a durable dispatch authorization record.",
                    investigation_id=action_snapshot.investigation_id,
                ) from exc
            except (PersistenceError, AuditEventError) as exc:
                raise ApprovalServiceError(
                    "APPROVAL.PERSISTENCE_FAILED",
                    "Action authorization could not be durably consumed.",
                    investigation_id=action_snapshot.investigation_id,
                ) from exc

            try:
                result = dispatcher(action_snapshot)
            except Exception as exc:
                self._record_dispatch_outcome(
                    action_snapshot=action_snapshot,
                    approval=approval,
                    timestamp=datetime.now(timezone.utc),
                    status="UNKNOWN",
                    error_code="APPROVAL.DISPATCH_FAILED",
                )
                raise ApprovalServiceError(
                    "APPROVAL.DISPATCH_FAILED",
                    "Protected action dispatch failed; authorization remains consumed and outcome may be unknown.",
                    investigation_id=action_snapshot.investigation_id,
                    details={"authorization_consumed": True, "outcome": "unknown"},
                ) from exc

            self._record_dispatch_outcome(
                action_snapshot=action_snapshot,
                approval=approval,
                timestamp=datetime.now(timezone.utc),
                status="COMPLETED",
                error_code=None,
            )
            return result

    def inspect_approval(
        self,
        *,
        action: CanonicalAction,
        approval_id: UUID,
        now: datetime | None = None,
    ) -> ApprovalContract:
        """Check registered approval state without consuming or dispatching it."""
        current_time = now or datetime.now(timezone.utc)
        self._require_aware_utc(
            current_time,
            investigation_id=action.investigation_id,
            field_name="now",
        )
        action_snapshot, actual_hash = self._validated_action_snapshot(action)
        approval = self._load_and_validate_approval(
            action_snapshot=action_snapshot,
            actual_hash=actual_hash,
            approval_id=approval_id,
            current_time=current_time.astimezone(timezone.utc),
        )
        try:
            with self.database.transaction(write=False) as connection:
                execution = connection.execute(
                    "SELECT 1 FROM action_executions WHERE investigation_id = ? AND action_id = ?",
                    (str(action_snapshot.investigation_id), str(action_snapshot.action_id)),
                ).fetchone()
        except (sqlite3.Error, PersistenceError) as exc:
            raise ApprovalServiceError(
                "APPROVAL.PERSISTENCE_FAILED",
                "Approval execution state could not be inspected.",
                investigation_id=action_snapshot.investigation_id,
            ) from exc
        if execution is not None:
            raise ApprovalServiceError(
                "APPROVAL.REPLAY_BLOCKED",
                "This approved action has already been consumed or attempted.",
                investigation_id=action_snapshot.investigation_id,
            )
        return approval

    def _load_and_validate_approval(
        self,
        *,
        action_snapshot: CanonicalAction,
        actual_hash: str,
        approval_id: UUID,
        current_time: datetime,
        connection: sqlite3.Connection | None = None,
    ) -> ApprovalContract:
        if connection is None:
            with self.database.transaction(write=False) as read_connection:
                row = self._approval_row(read_connection, approval_id)
                latest = self._latest_approval_row(
                    read_connection,
                    action_snapshot.investigation_id,
                    action_snapshot.action_id,
                )
        else:
            row = self._approval_row(connection, approval_id)
            latest = self._latest_approval_row(
                connection,
                action_snapshot.investigation_id,
                action_snapshot.action_id,
            )
        if row is None:
            raise ApprovalServiceError(
                "APPROVAL.NOT_REGISTERED",
                "No backend-registered approval exists for this approval ID.",
                investigation_id=action_snapshot.investigation_id,
            )
        approval = ApprovalContract(
            approval_id=UUID(row["approval_id"]),
            investigation_id=UUID(row["investigation_id"]),
            action_id=UUID(row["action_id"]),
            action_hash=row["action_hash"],
            decision=ApprovalDecision(row["decision"]),
            reviewer_identity=row["reviewer_identity"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
        )
        if approval.investigation_id != action_snapshot.investigation_id:
            raise ApprovalServiceError(
                "APPROVAL.INVESTIGATION_MISMATCH",
                "The approval is bound to a different investigation.",
                investigation_id=action_snapshot.investigation_id,
            )
        if approval.action_id != action_snapshot.action_id:
            raise ApprovalServiceError(
                "APPROVAL.ACTION_MISMATCH",
                "The approval is bound to a different action.",
                investigation_id=action_snapshot.investigation_id,
            )
        if latest is None or latest["approval_id"] != str(approval.approval_id):
            raise ApprovalServiceError(
                "APPROVAL.SUPERSEDED",
                "A later reviewer decision superseded this approval.",
                investigation_id=action_snapshot.investigation_id,
            )
        if approval.action_hash != actual_hash:
            raise ApprovalServiceError(
                "APPROVAL.PARAMETERS_CHANGED",
                "Action parameters differ from those approved.",
                investigation_id=action_snapshot.investigation_id,
            )
        if current_time < approval.timestamp:
            raise ApprovalServiceError(
                "APPROVAL.NOT_YET_VALID",
                "The approval timestamp is in the future.",
                investigation_id=action_snapshot.investigation_id,
            )
        if current_time >= approval.expires_at:
            raise ApprovalServiceError(
                "APPROVAL.EXPIRED",
                "The approval has expired.",
                investigation_id=action_snapshot.investigation_id,
            )
        if approval.decision != ApprovalDecision.APPROVED:
            raise ApprovalServiceError(
                "APPROVAL.REJECTED",
                "The action was rejected and cannot be dispatched.",
                investigation_id=action_snapshot.investigation_id,
            )
        return approval

    @staticmethod
    def _approval_row(
        connection: sqlite3.Connection,
        approval_id: UUID,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM approvals WHERE approval_id = ?",
            (str(approval_id),),
        ).fetchone()

    @staticmethod
    def _latest_approval_row(
        connection: sqlite3.Connection,
        investigation_id: UUID,
        action_id: UUID,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT approval_id FROM approvals WHERE investigation_id = ? AND action_id = ? "
            "ORDER BY rowid DESC LIMIT 1",
            (str(investigation_id), str(action_id)),
        ).fetchone()

    def _record_dispatch_outcome(
        self,
        *,
        action_snapshot: CanonicalAction,
        approval: ApprovalContract,
        timestamp: datetime,
        status: str,
        error_code: str | None,
    ) -> None:
        event_type = (
            AuditEventType.ACTION_DISPATCHED
            if status == "COMPLETED"
            else AuditEventType.ACTION_DISPATCH_FAILED
        )
        try:
            with self.database.transaction() as connection:
                connection.execute(
                    """
                    UPDATE action_executions
                    SET status = ?, completed_at = ?, error_code = ?
                    WHERE investigation_id = ? AND action_id = ? AND approval_id = ?
                    """,
                    (
                        status,
                        timestamp.isoformat(),
                        error_code,
                        str(action_snapshot.investigation_id),
                        str(action_snapshot.action_id),
                        str(approval.approval_id),
                    ),
                )
                AuditEventService.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=action_snapshot.investigation_id,
                        actor="approval_service",
                        actor_type=AuditActorType.SERVICE,
                        event_type=event_type,
                        timestamp=timestamp,
                        action_id=action_snapshot.action_id,
                        details={
                            "approval_id": str(approval.approval_id),
                            "execution_status": status,
                            "error_code": error_code,
                        },
                    ),
                )
                if status == "UNKNOWN":
                    AuditEventService.append_in_transaction(
                        connection,
                        AuditEvent(
                            event_id=uuid4(),
                            investigation_id=action_snapshot.investigation_id,
                            actor="approval_service",
                            actor_type=AuditActorType.SERVICE,
                            event_type=AuditEventType.ACTION_OUTCOME_UNKNOWN,
                            timestamp=timestamp,
                            action_id=action_snapshot.action_id,
                            details={"approval_id": str(approval.approval_id)},
                        ),
                    )
        except (sqlite3.Error, PersistenceError, AuditEventError) as exc:
            raise ApprovalServiceError(
                "APPROVAL.OUTCOME_PERSISTENCE_FAILED",
                "The dispatch outcome could not be durably recorded; replay remains blocked.",
                investigation_id=action_snapshot.investigation_id,
                details={"authorization_consumed": True, "outcome": "unknown"},
            ) from exc

    def recover_interrupted_dispatches(self) -> int:
        """Mark stale dispatch reservations UNKNOWN after an exclusive restart.

        Call only during startup when no worker from the prior process can still
        be executing. Existing DISPATCHING rows already prevent replay if this
        recovery step is omitted.
        """
        now = datetime.now(timezone.utc)
        try:
            with self.database.transaction() as connection:
                rows = connection.execute(
                    "SELECT investigation_id, action_id, approval_id FROM action_executions "
                    "WHERE status = 'DISPATCHING'"
                ).fetchall()
                for row in rows:
                    connection.execute(
                        """
                        UPDATE action_executions
                        SET status = 'UNKNOWN', completed_at = ?, error_code = 'OUTCOME_UNKNOWN'
                        WHERE investigation_id = ? AND action_id = ? AND status = 'DISPATCHING'
                        """,
                        (
                            now.isoformat(),
                            row["investigation_id"],
                            row["action_id"],
                        ),
                    )
                    AuditEventService.append_in_transaction(
                        connection,
                        AuditEvent(
                            event_id=uuid4(),
                            investigation_id=UUID(row["investigation_id"]),
                            actor="approval_service",
                            actor_type=AuditActorType.SERVICE,
                            event_type=AuditEventType.ACTION_OUTCOME_UNKNOWN,
                            timestamp=now,
                            action_id=UUID(row["action_id"]),
                            details={"approval_id": row["approval_id"], "recovered": True},
                        ),
                    )
        except (sqlite3.Error, PersistenceError, AuditEventError) as exc:
            raise ApprovalServiceError(
                "APPROVAL.RECOVERY_FAILED",
                "Interrupted action dispatch records could not be reconciled.",
                investigation_id=UUID(rows[0]["investigation_id"]) if "rows" in locals() and rows else None,
            ) from exc
        return len(rows)

    @classmethod
    def _validated_action_snapshot(
        cls,
        action: CanonicalAction,
    ) -> tuple[CanonicalAction, str]:
        try:
            canonical_parameters = cls.canonicalize_parameters(action.canonical_parameters)
            actual_hash = cls._hash_canonical_action(canonical_parameters, action.action_type)
        except ValueError as exc:
            raise ApprovalServiceError(
                "APPROVAL.INVALID_PARAMETERS",
                "Action parameters are not valid canonical JSON.",
                investigation_id=action.investigation_id,
            ) from exc
        if actual_hash != action.action_hash:
            raise ApprovalServiceError(
                "APPROVAL.ACTION_HASH_MISMATCH",
                "The supplied action hash does not match canonical action parameters.",
                investigation_id=action.investigation_id,
            )
        snapshot = CanonicalAction(
            action_id=action.action_id,
            investigation_id=action.investigation_id,
            action_type=action.action_type,
            canonical_parameters=json.loads(canonical_parameters),
            action_hash=actual_hash,
        )
        return snapshot, actual_hash

    @staticmethod
    def _require_aware_utc(
        value: datetime,
        *,
        investigation_id: UUID,
        field_name: str,
    ) -> None:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ApprovalServiceError(
                "APPROVAL.INVALID_TIMESTAMP",
                f"{field_name} must be a timezone-aware timestamp.",
                investigation_id=investigation_id,
            )
