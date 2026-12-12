"""SQLite-backed deterministic investigation state machine."""

import sqlite3
from collections.abc import Callable
from datetime import datetime
from types import MappingProxyType
from uuid import UUID, uuid4

from shared.contracts import (
    AuditActorType,
    AuditEvent,
    AuditEventType,
    InvestigationMetadata,
    InvestigationStateSnapshot,
    InvestigationStatus,
    InvestigationTransitionRecord,
    InvestigationTransitionRequest,
    StandardError,
)

from .audit import AuditEventError, AuditEventService
from .persistence import PersistenceError, SQLiteDatabase


TRANSITIONS = MappingProxyType(
    {
        InvestigationStatus.CREATED: frozenset(
            {InvestigationStatus.PLANNED, InvestigationStatus.FAILED, InvestigationStatus.CANCELLED}
        ),
        InvestigationStatus.PLANNED: frozenset(
            {
                InvestigationStatus.AWAITING_APPROVAL,
                InvestigationStatus.EXECUTING,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }
        ),
        InvestigationStatus.AWAITING_APPROVAL: frozenset(
            {
                InvestigationStatus.PLANNED,
                InvestigationStatus.EXECUTING,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }
        ),
        InvestigationStatus.EXECUTING: frozenset(
            {
                InvestigationStatus.VERIFYING,
                InvestigationStatus.NEEDS_MORE_EVIDENCE,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }
        ),
        InvestigationStatus.VERIFYING: frozenset(
            {
                InvestigationStatus.AUDITING,
                InvestigationStatus.NEEDS_MORE_EVIDENCE,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }
        ),
        InvestigationStatus.AUDITING: frozenset(
            {
                InvestigationStatus.AWAITING_HUMAN_REVIEW,
                InvestigationStatus.NEEDS_MORE_EVIDENCE,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }
        ),
        InvestigationStatus.NEEDS_MORE_EVIDENCE: frozenset(
            {InvestigationStatus.PLANNED, InvestigationStatus.FAILED, InvestigationStatus.CANCELLED}
        ),
        InvestigationStatus.AWAITING_HUMAN_REVIEW: frozenset(
            {
                InvestigationStatus.COMPLETED,
                InvestigationStatus.NEEDS_MORE_EVIDENCE,
                InvestigationStatus.PLANNED,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }
        ),
        InvestigationStatus.COMPLETED: frozenset(),
        InvestigationStatus.FAILED: frozenset(),
        InvestigationStatus.CANCELLED: frozenset(),
    }
)


class InvestigationStateError(RuntimeError):
    """Structured state transition error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        investigation_id: UUID,
        details: dict[str, str | int | bool] | None = None,
    ) -> None:
        self.error = StandardError(
            code=code,
            message=message,
            retryable=False,
            component="investigation_state",
            investigation_id=investigation_id,
            details=details or {},
        )
        super().__init__(message)


CompletionEvidenceVerifier = Callable[[UUID, UUID, UUID], bool]


class InvestigationStateMachine:
    """Persist state and immutable transition history using optimistic versions.

    The default database is isolated in-memory storage for tests and explicitly
    ephemeral use. Application composition must inject the file-backed shared
    database to obtain restart and cross-service persistence.
    """

    def __init__(
        self,
        *,
        database: SQLiteDatabase | None = None,
        completion_evidence_verifier: CompletionEvidenceVerifier | None = None,
    ) -> None:
        self.database = database or SQLiteDatabase(":memory:")
        self._completion_evidence_verifier = completion_evidence_verifier

    def register(self, investigation: InvestigationMetadata) -> InvestigationStateSnapshot:
        investigation_id = investigation.investigation_id
        if investigation.status != InvestigationStatus.CREATED:
            raise InvestigationStateError(
                "INVESTIGATION.INVALID_INITIAL_STATE",
                "An investigation must be registered in CREATED state.",
                investigation_id=investigation_id,
                details={"status": investigation.status.value},
            )
        try:
            with self.database.transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO investigations (
                        investigation_id, status, version, metadata_json, updated_at
                    ) VALUES (?, ?, 0, ?, ?)
                    """,
                    (
                        str(investigation_id),
                        InvestigationStatus.CREATED.value,
                        investigation.model_dump_json(),
                        investigation.updated_at.isoformat(),
                    ),
                )
                AuditEventService.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=investigation_id,
                        actor=investigation.created_by,
                        actor_type=AuditActorType.HUMAN,
                        event_type=AuditEventType.INVESTIGATION_CREATED,
                        timestamp=investigation.created_at,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise InvestigationStateError(
                "INVESTIGATION.ALREADY_REGISTERED",
                "The investigation is already registered or its audit event conflicts.",
                investigation_id=investigation_id,
            ) from exc
        except (PersistenceError, AuditEventError) as exc:
            raise InvestigationStateError(
                "INVESTIGATION.PERSISTENCE_FAILED",
                "Investigation registration could not be persisted.",
                investigation_id=investigation_id,
            ) from exc
        return self.get(investigation_id)

    def get(self, investigation_id: UUID) -> InvestigationStateSnapshot:
        try:
            with self.database.transaction(write=False) as connection:
                row = connection.execute(
                    "SELECT status, version, metadata_json, updated_at FROM investigations "
                    "WHERE investigation_id = ?",
                    (str(investigation_id),),
                ).fetchone()
                if row is None:
                    raise self._not_found(investigation_id)
                transition_rows = connection.execute(
                    "SELECT * FROM state_transitions WHERE investigation_id = ? ORDER BY version",
                    (str(investigation_id),),
                ).fetchall()
        except InvestigationStateError:
            raise
        except (sqlite3.Error, PersistenceError) as exc:
            raise InvestigationStateError(
                "INVESTIGATION.PERSISTENCE_FAILED",
                "Investigation state could not be read from durable storage.",
                investigation_id=investigation_id,
            ) from exc
        metadata_data = InvestigationMetadata.model_validate_json(row["metadata_json"]).model_dump(
            mode="python"
        )
        metadata_data["status"] = InvestigationStatus(row["status"])
        metadata_data["updated_at"] = datetime.fromisoformat(row["updated_at"])
        records = tuple(
            InvestigationTransitionRecord(
                transition_id=UUID(item["transition_id"]),
                investigation_id=UUID(item["investigation_id"]),
                actor=item["actor"],
                actor_type=AuditActorType(item["actor_type"]),
                timestamp=datetime.fromisoformat(item["timestamp"]),
                previous_state=InvestigationStatus(item["previous_state"]),
                next_state=InvestigationStatus(item["next_state"]),
                reason=item["reason"],
                version=item["version"],
                validation_evidence_id=(
                    UUID(item["validation_evidence_id"])
                    if item["validation_evidence_id"]
                    else None
                ),
                human_review_evidence_id=(
                    UUID(item["human_review_evidence_id"])
                    if item["human_review_evidence_id"]
                    else None
                ),
            )
            for item in transition_rows
        )
        return InvestigationStateSnapshot(
            investigation=InvestigationMetadata.model_validate(metadata_data),
            version=row["version"],
            transition_history=records,
        )

    def transition(
        self,
        request: InvestigationTransitionRequest,
    ) -> InvestigationStateSnapshot:
        investigation_id = request.investigation_id
        current = self.get(investigation_id)
        self._validate_transition(current, request)
        if request.next_state == InvestigationStatus.COMPLETED:
            self._validate_completion(
                investigation_id=investigation_id,
                actor_type=request.actor_type,
                validation_evidence_id=request.validation_evidence_id,
                human_review_evidence_id=request.human_review_evidence_id,
            )

        next_version = request.expected_version + 1
        transition = InvestigationTransitionRecord(
            investigation_id=investigation_id,
            actor=request.actor,
            actor_type=request.actor_type,
            timestamp=request.timestamp,
            previous_state=request.expected_state,
            next_state=request.next_state,
            reason=request.reason,
            version=next_version,
            validation_evidence_id=request.validation_evidence_id,
            human_review_evidence_id=request.human_review_evidence_id,
        )
        metadata_json = current.investigation.model_copy(
            update={"status": request.next_state, "updated_at": request.timestamp}
        ).model_dump_json()
        try:
            with self.database.transaction() as connection:
                row = connection.execute(
                    "SELECT status, version, metadata_json, updated_at FROM investigations "
                    "WHERE investigation_id = ?",
                    (str(investigation_id),),
                ).fetchone()
                if row is None:
                    raise self._not_found(investigation_id)
                latest = self._snapshot_data(row)
                self._validate_transition(latest, request)
                changed = connection.execute(
                    """
                    UPDATE investigations
                    SET status = ?, version = ?, metadata_json = ?, updated_at = ?
                    WHERE investigation_id = ? AND status = ? AND version = ?
                    """,
                    (
                        request.next_state.value,
                        next_version,
                        metadata_json,
                        request.timestamp.isoformat(),
                        str(investigation_id),
                        request.expected_state.value,
                        request.expected_version,
                    ),
                ).rowcount
                if changed != 1:
                    raise self._stale_error(
                        investigation_id,
                        expected_state=request.expected_state,
                        expected_version=request.expected_version,
                        current_state=latest.investigation.status,
                        current_version=latest.version,
                    )
                connection.execute(
                    """
                    INSERT INTO state_transitions (
                        transition_id, investigation_id, actor, actor_type, timestamp,
                        previous_state, next_state, reason, version,
                        validation_evidence_id, human_review_evidence_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(transition.transition_id),
                        str(investigation_id),
                        transition.actor,
                        transition.actor_type.value,
                        transition.timestamp.isoformat(),
                        transition.previous_state.value,
                        transition.next_state.value,
                        transition.reason,
                        transition.version,
                        str(transition.validation_evidence_id)
                        if transition.validation_evidence_id
                        else None,
                        str(transition.human_review_evidence_id)
                        if transition.human_review_evidence_id
                        else None,
                    ),
                )
                AuditEventService.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=investigation_id,
                        actor=request.actor,
                        actor_type=request.actor_type,
                        event_type=AuditEventType.STATE_TRANSITION,
                        timestamp=request.timestamp,
                        evidence_ids=tuple(
                            evidence_id
                            for evidence_id in (
                                request.validation_evidence_id,
                                request.human_review_evidence_id,
                            )
                            if evidence_id is not None
                        ),
                        details={
                            "previous_state": request.expected_state.value,
                            "next_state": request.next_state.value,
                            "version": next_version,
                            "reason": request.reason,
                        },
                    ),
                )
        except InvestigationStateError:
            raise
        except (sqlite3.IntegrityError, PersistenceError, AuditEventError) as exc:
            raise InvestigationStateError(
                "INVESTIGATION.PERSISTENCE_FAILED",
                "The investigation transition could not be committed.",
                investigation_id=investigation_id,
            ) from exc
        return self.get(investigation_id)

    def _validate_transition(
        self,
        snapshot: InvestigationStateSnapshot,
        request: InvestigationTransitionRequest,
    ) -> None:
        state = snapshot.investigation.status
        version = snapshot.version
        if state != request.expected_state or version != request.expected_version:
            raise self._stale_error(
                request.investigation_id,
                expected_state=request.expected_state,
                expected_version=request.expected_version,
                current_state=state,
                current_version=version,
            )
        if request.timestamp < snapshot.investigation.updated_at:
            raise InvestigationStateError(
                "INVESTIGATION.TIMESTAMP_REGRESSION",
                "A transition timestamp cannot precede the current investigation timestamp.",
                investigation_id=request.investigation_id,
            )
        if request.next_state not in TRANSITIONS[state]:
            raise InvestigationStateError(
                "INVESTIGATION.INVALID_TRANSITION",
                "The requested investigation state transition is not allowed.",
                investigation_id=request.investigation_id,
                details={"current_state": state.value, "next_state": request.next_state.value},
            )

    def _validate_completion(
        self,
        *,
        investigation_id: UUID,
        actor_type: AuditActorType,
        validation_evidence_id: UUID | None,
        human_review_evidence_id: UUID | None,
    ) -> None:
        if actor_type == AuditActorType.AGENT:
            raise InvestigationStateError(
                "INVESTIGATION.AGENT_COMPLETION_FORBIDDEN",
                "Agents cannot transition an investigation directly to COMPLETED.",
                investigation_id=investigation_id,
            )
        if validation_evidence_id is None:
            raise InvestigationStateError(
                "INVESTIGATION.VALIDATION_REQUIRED",
                "Completion requires recorded evidence of successful validation.",
                investigation_id=investigation_id,
            )
        if human_review_evidence_id is None:
            raise InvestigationStateError(
                "INVESTIGATION.HUMAN_REVIEW_REQUIRED",
                "Completion requires recorded human-review evidence.",
                investigation_id=investigation_id,
            )
        if validation_evidence_id == human_review_evidence_id:
            raise InvestigationStateError(
                "INVESTIGATION.EVIDENCE_TYPES_REQUIRED",
                "Validation and human-review evidence must be distinct records.",
                investigation_id=investigation_id,
            )
        if self._completion_evidence_verifier is None:
            raise InvestigationStateError(
                "INVESTIGATION.EVIDENCE_VERIFIER_UNAVAILABLE",
                "Completion evidence cannot be verified; completion is blocked.",
                investigation_id=investigation_id,
            )
        try:
            recorded = self._completion_evidence_verifier(
                investigation_id,
                validation_evidence_id,
                human_review_evidence_id,
            )
        except Exception as exc:
            raise InvestigationStateError(
                "INVESTIGATION.EVIDENCE_VERIFICATION_FAILED",
                "Completion evidence verification failed; completion is blocked.",
                investigation_id=investigation_id,
            ) from exc
        if recorded is not True:
            raise InvestigationStateError(
                "INVESTIGATION.EVIDENCE_NOT_RECORDED",
                "Successful validation and human-review evidence are not recorded for this investigation.",
                investigation_id=investigation_id,
            )

    @staticmethod
    def _snapshot_data(row: sqlite3.Row) -> InvestigationStateSnapshot:
        metadata = InvestigationMetadata.model_validate_json(row["metadata_json"])
        return InvestigationStateSnapshot(
            investigation=metadata.model_copy(
                update={
                    "status": InvestigationStatus(row["status"]),
                    "updated_at": datetime.fromisoformat(row["updated_at"]),
                }
            ),
            version=row["version"],
            transition_history=(),
        )

    @staticmethod
    def _stale_error(
        investigation_id: UUID,
        *,
        expected_state: InvestigationStatus,
        expected_version: int,
        current_state: InvestigationStatus,
        current_version: int,
    ) -> InvestigationStateError:
        return InvestigationStateError(
            "INVESTIGATION.STALE_STATE",
            "The investigation state changed; reload it before retrying.",
            investigation_id=investigation_id,
            details={
                "expected_state": expected_state.value,
                "current_state": current_state.value,
                "expected_version": expected_version,
                "current_version": current_version,
            },
        )

    @staticmethod
    def _not_found(investigation_id: UUID) -> InvestigationStateError:
        return InvestigationStateError(
            "INVESTIGATION.NOT_FOUND",
            "The investigation is not registered in this state machine.",
            investigation_id=investigation_id,
        )
