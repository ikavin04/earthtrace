"""Backend-authenticated human-review evidence recording."""

import sqlite3
from collections.abc import Callable
from uuid import UUID, uuid4

from shared.contracts import (
    AuditActorType,
    AuditEvent,
    AuditEventType,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    HumanReviewDecision,
    HumanReviewOutcome,
    SourceProvenance,
    StandardError,
)

from evidence.ledger import EvidenceLedger, EvidenceLedgerError
from .audit import AuditEventError, AuditEventService
from .persistence import PersistenceError, SQLiteDatabase


ReviewerAuthenticator = Callable[[str], bool]


class HumanReviewError(RuntimeError):
    """Structured human-review authentication or persistence error."""

    def __init__(self, code: str, message: str, investigation_id: UUID | None) -> None:
        self.error = StandardError(
            code=code,
            message=message,
            retryable=False,
            component="human_review",
            investigation_id=investigation_id,
        )
        super().__init__(message)


class HumanReviewService:
    """Record human evidence only when an injected trusted authenticator succeeds.

    Authentication is deliberately dependency-injected. The repository has no
    identity provider or API layer, so callers must not treat a reviewer string
    alone as proof of identity.
    """

    def __init__(
        self,
        *,
        ledger: EvidenceLedger,
        database: SQLiteDatabase,
        reviewer_authenticator: ReviewerAuthenticator | None,
    ) -> None:
        self._ledger = ledger
        self._database = database
        self._reviewer_authenticator = reviewer_authenticator

    def authenticate_reviewer(self, decision: HumanReviewDecision) -> None:
        if self._reviewer_authenticator is None:
            self._record_authentication_failure(decision, "AUTHENTICATOR_UNAVAILABLE")
            raise HumanReviewError(
                "HUMAN_REVIEW.AUTHENTICATOR_UNAVAILABLE",
                "Human-review identity cannot be verified; the decision was not recorded.",
                decision.investigation_id,
            )
        try:
            authenticated = self._reviewer_authenticator(decision.reviewer_identity)
        except Exception as exc:
            self._record_authentication_failure(decision, "AUTHENTICATOR_ERROR")
            raise HumanReviewError(
                "HUMAN_REVIEW.AUTHENTICATION_FAILED",
                "Human-review identity verification failed; the decision was not recorded.",
                decision.investigation_id,
            ) from exc
        if authenticated is not True:
            self._record_authentication_failure(decision, "IDENTITY_REJECTED")
            raise HumanReviewError(
                "HUMAN_REVIEW.UNAUTHENTICATED",
                "The reviewer identity is not authenticated; the decision was not recorded.",
                decision.investigation_id,
            )

    def record_decision(self, decision: HumanReviewDecision) -> EvidenceRecord:
        self.authenticate_reviewer(decision)

        evidence_id = decision.evidence_id
        evidence = EvidenceRecord(
            evidence_id=evidence_id,
            investigation_id=decision.investigation_id,
            evidence_type=EvidenceType.HUMAN,
            provenance=SourceProvenance(
                source="Authenticated human review",
                source_file_reference=f"human-review:{decision.review_id}",
                retrieval_timestamp=decision.timestamp,
            ),
            observation_or_exact_text=decision.comments
            or f"Authenticated reviewer decision: {decision.decision.value}.",
            structured_result={
                "review_id": str(decision.review_id),
                "reviewer_identity": decision.reviewer_identity,
                "decision": decision.decision.value,
            },
            verification_status=EvidenceVerificationStatus.VERIFIED,
            relationships=tuple(
                EvidenceRelationship(
                    related_evidence_id=evidence_id,
                    relationship_type=EvidenceRelationshipType.RELATED,
                )
                for evidence_id in decision.related_evidence_ids
            ),
        )
        event_type = (
            AuditEventType.HUMAN_APPROVAL
            if decision.decision == HumanReviewOutcome.APPROVED
            else AuditEventType.HUMAN_REJECTION
            if decision.decision == HumanReviewOutcome.REJECTED
            else AuditEventType.HUMAN_REVIEW_DECISION
        )
        event = AuditEvent(
            event_id=uuid4(),
            investigation_id=decision.investigation_id,
            actor=decision.reviewer_identity,
            actor_type=AuditActorType.HUMAN,
            event_type=event_type,
            timestamp=decision.timestamp,
            evidence_ids=(evidence_id, *decision.related_evidence_ids),
            details={
                "review_id": str(decision.review_id),
                "decision": decision.decision.value,
            },
        )
        try:
            return self._ledger._append_authenticated_human_review(
                evidence,
                (event,),
            )
        except (EvidenceLedgerError, sqlite3.Error, PersistenceError, AuditEventError) as exc:
            raise HumanReviewError(
                "HUMAN_REVIEW.PERSISTENCE_FAILED",
                "The authenticated human-review decision could not be durably recorded.",
                decision.investigation_id,
            ) from exc

    def _record_authentication_failure(
        self,
        decision: HumanReviewDecision,
        reason_code: str,
    ) -> None:
        try:
            with self._database.transaction() as connection:
                exists = connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(decision.investigation_id),),
                ).fetchone()
                if exists is None:
                    return
                AuditEventService.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=uuid4(),
                        investigation_id=decision.investigation_id,
                        actor="human_review_service",
                        actor_type=AuditActorType.SYSTEM,
                        event_type=AuditEventType.SECURITY_DECISION,
                        timestamp=decision.timestamp,
                        details={
                            "decision": "DENIED",
                            "reason_code": reason_code,
                        },
                    ),
                )
        except (sqlite3.Error, PersistenceError, AuditEventError) as exc:
            raise HumanReviewError(
                "HUMAN_REVIEW.AUDIT_FAILURE",
                "The failed human-review authentication could not be audited.",
                decision.investigation_id,
            ) from exc
