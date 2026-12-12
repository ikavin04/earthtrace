"""Durable append-only Evidence Ledger."""

import sqlite3
from uuid import UUID, uuid4

from shared.contracts import (
    AuditActorType,
    AuditEvent,
    AuditEventType,
    EvidenceRecord,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
)

from services.audit import AuditEventError, AuditEventService
from services.persistence import PersistenceError, SQLiteDatabase


class EvidenceLedgerError(RuntimeError):
    """Raised when an evidence record or relationship cannot be persisted safely."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class EvidenceLedger:
    """Stores immutable evidence and validated relationships in SQLite."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def investigation_exists(self, investigation_id: UUID) -> bool:
        try:
            with self._database.transaction(write=False) as connection:
                row = connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(investigation_id),),
                ).fetchone()
        except (sqlite3.Error, PersistenceError) as exc:
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_FAILED",
                "Investigation existence could not be verified.",
            ) from exc
        return row is not None

    def append(
        self,
        record: EvidenceRecord,
        *,
        additional_audit_events: tuple[AuditEvent, ...] = (),
    ) -> EvidenceRecord:
        return self._append_bundle(
            (record,),
            additional_audit_events,
            allow_human=False,
        )[0]

    def append_bundle(
        self,
        records: tuple[EvidenceRecord, ...],
        *,
        additional_audit_events: tuple[AuditEvent, ...] = (),
    ) -> tuple[EvidenceRecord, ...]:
        """Append related records and their audit events in one transaction."""
        return self._append_bundle(
            records,
            additional_audit_events,
            allow_human=False,
        )

    def _append_bundle(
        self,
        records: tuple[EvidenceRecord, ...],
        additional_audit_events: tuple[AuditEvent, ...],
        *,
        allow_human: bool,
    ) -> tuple[EvidenceRecord, ...]:
        if not records:
            raise EvidenceLedgerError(
                "EVIDENCE.EMPTY_BUNDLE",
                "At least one evidence record is required.",
            )
        if len({record.evidence_id for record in records}) != len(records):
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_CONFLICT",
                "Evidence bundle contains duplicate record identifiers.",
            )
        if len({record.investigation_id for record in records}) != 1:
            raise EvidenceLedgerError(
                "EVIDENCE.INVESTIGATION_MISMATCH",
                "All records in an evidence bundle must belong to one investigation.",
            )
        if allow_human:
            if any(record.evidence_type != EvidenceType.HUMAN for record in records):
                raise EvidenceLedgerError(
                    "HUMAN_REVIEW.INVALID_EVIDENCE_TYPE",
                    "The authenticated review service may append only HUMAN evidence.",
                )
        elif any(record.evidence_type == EvidenceType.HUMAN for record in records):
            raise EvidenceLedgerError(
                "HUMAN_REVIEW.TRUSTED_SERVICE_REQUIRED",
                "Human-review evidence must be created through the authenticated review service.",
            )

        investigation_id = records[0].investigation_id
        if any(event.investigation_id != investigation_id for event in additional_audit_events):
            raise EvidenceLedgerError(
                "EVIDENCE.AUDIT_INVESTIGATION_MISMATCH",
                "Additional audit events must belong to the evidence investigation.",
            )
        return self._persist_bundle(
            records,
            additional_audit_events,
            investigation_id,
        )

    def _append_authenticated_human_review(
        self,
        record: EvidenceRecord,
        additional_audit_events: tuple[AuditEvent, ...],
    ) -> EvidenceRecord:
        return self._append_bundle(
            (record,),
            additional_audit_events,
            allow_human=True,
        )[0]

    def _persist_bundle(
        self,
        records: tuple[EvidenceRecord, ...],
        additional_audit_events: tuple[AuditEvent, ...],
        investigation_id: UUID,
    ) -> tuple[EvidenceRecord, ...]:
        try:
            with self._database.transaction() as connection:
                investigation = connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(investigation_id),),
                ).fetchone()
                if investigation is None:
                    raise EvidenceLedgerError(
                        "EVIDENCE.INVESTIGATION_NOT_FOUND",
                        "Evidence cannot be appended to an unknown investigation.",
                    )

                bundle_records = {record.evidence_id: record for record in records}
                bundle_relationships: list[
                    tuple[UUID, UUID, EvidenceRelationshipType]
                ] = []

                validated_existing_targets: set[UUID] = set()
                for record in records:
                    relation_targets: dict[
                        tuple[UUID, EvidenceRelationshipType], None
                    ] = {}
                    for evidence_id in record.related_evidence_ids:
                        relation_targets[
                            (evidence_id, EvidenceRelationshipType.RELATED)
                        ] = None
                    for relationship in record.relationships:
                        relation_targets[
                            (
                                relationship.related_evidence_id,
                                relationship.relationship_type,
                            )
                        ] = None

                    for related_id, relationship_type in relation_targets:
                        if related_id == record.evidence_id:
                            raise EvidenceLedgerError(
                                "EVIDENCE.SELF_REFERENCE",
                                "Evidence records cannot reference themselves.",
                            )
                        if (
                            related_id not in bundle_records
                            and related_id not in validated_existing_targets
                        ):
                            related = connection.execute(
                                "SELECT investigation_id FROM evidence_records WHERE evidence_id = ?",
                                (str(related_id),),
                            ).fetchone()
                            if related is None:
                                raise EvidenceLedgerError(
                                    "EVIDENCE.REFERENCE_NOT_FOUND",
                                    "Every related evidence reference must already exist.",
                                )
                            if related["investigation_id"] != str(investigation_id):
                                raise EvidenceLedgerError(
                                    "EVIDENCE.INVESTIGATION_MISMATCH",
                                    "Related evidence must belong to the same investigation.",
                                )
                            validated_existing_targets.add(related_id)
                        bundle_relationships.append(
                            (record.evidence_id, related_id, relationship_type)
                        )

                for record in records:
                    connection.execute(
                        """
                        INSERT INTO evidence_records (
                            evidence_id, investigation_id, evidence_type,
                            verification_status, record_json
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            str(record.evidence_id),
                            str(record.investigation_id),
                            record.evidence_type.value,
                            record.verification_status.value,
                            record.model_dump_json(),
                        ),
                    )

                for record_id, related_id, relationship_type in bundle_relationships:
                    connection.execute(
                        """
                        INSERT INTO evidence_relationships (
                            source_evidence_id, target_evidence_id, relationship_type
                        ) VALUES (?, ?, ?)
                        """,
                        (
                            str(record_id),
                            str(related_id),
                            relationship_type.value,
                        ),
                    )

                for record in records:
                    AuditEventService.append_in_transaction(
                        connection,
                        AuditEvent(
                            event_id=uuid4(),
                            investigation_id=record.investigation_id,
                            actor="evidence_ledger",
                            actor_type=AuditActorType.SERVICE,
                            event_type=AuditEventType.EVIDENCE_CREATED,
                            evidence_ids=(record.evidence_id,),
                            details={"evidence_type": record.evidence_type.value},
                        ),
                    )

                for event in additional_audit_events:
                    AuditEventService.append_in_transaction(connection, event)
        except EvidenceLedgerError:
            raise
        except (sqlite3.IntegrityError, AuditEventError) as exc:
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_CONFLICT",
                "The evidence record conflicts with existing ledger data.",
            ) from exc
        except PersistenceError:
            raise
        return records

    def get(self, evidence_id: UUID) -> EvidenceRecord:
        try:
            with self._database.transaction(write=False) as connection:
                row = connection.execute(
                    "SELECT record_json FROM evidence_records WHERE evidence_id = ?",
                    (str(evidence_id),),
                ).fetchone()
        except (sqlite3.Error, PersistenceError) as exc:
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_FAILED",
                "Evidence could not be read from durable storage.",
            ) from exc
        if row is None:
            raise EvidenceLedgerError("EVIDENCE.NOT_FOUND", "The requested evidence record does not exist.")
        return EvidenceRecord.model_validate_json(row["record_json"])

    def list_for_investigation(
        self,
        investigation_id: UUID,
        *,
        evidence_type: EvidenceType | None = None,
        verification_status: EvidenceVerificationStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[EvidenceRecord, ...]:
        if limit < 1 or limit > 1000 or offset < 0:
            raise ValueError("limit must be between 1 and 1000 and offset must be non-negative.")
        clauses = ["investigation_id = ?"]
        values: list[str | int] = [str(investigation_id)]
        if evidence_type is not None:
            clauses.append("evidence_type = ?")
            values.append(evidence_type.value)
        if verification_status is not None:
            clauses.append("verification_status = ?")
            values.append(verification_status.value)
        values.extend((limit, offset))
        try:
            with self._database.transaction(write=False) as connection:
                rows = connection.execute(
                    "SELECT record_json FROM evidence_records WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY rowid LIMIT ? OFFSET ?",
                    values,
                ).fetchall()
        except (sqlite3.Error, PersistenceError) as exc:
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_FAILED",
                "Evidence records could not be queried from durable storage.",
            ) from exc
        return tuple(EvidenceRecord.model_validate_json(row["record_json"]) for row in rows)

    def relationships_for(self, evidence_id: UUID) -> tuple[tuple[UUID, EvidenceRelationshipType], ...]:
        try:
            with self._database.transaction(write=False) as connection:
                rows = connection.execute(
                    """
                    SELECT target_evidence_id, relationship_type
                    FROM evidence_relationships WHERE source_evidence_id = ?
                    ORDER BY target_evidence_id, relationship_type
                    """,
                    (str(evidence_id),),
                ).fetchall()
        except (sqlite3.Error, PersistenceError) as exc:
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_FAILED",
                "Evidence relationships could not be read from durable storage.",
            ) from exc
        return tuple(
            (UUID(row["target_evidence_id"]), EvidenceRelationshipType(row["relationship_type"]))
            for row in rows
        )

    def has_successful_validation_and_human_review(
        self,
        investigation_id: UUID,
        validation_evidence_id: UUID,
        human_review_evidence_id: UUID,
    ) -> bool:
        if validation_evidence_id == human_review_evidence_id:
            return False
        try:
            with self._database.transaction(write=False) as connection:
                rows = connection.execute(
                    """
                    SELECT evidence_id, evidence_type, verification_status, record_json
                    FROM evidence_records
                    WHERE investigation_id = ? AND evidence_id IN (?, ?)
                    """,
                    (
                        str(investigation_id),
                        str(validation_evidence_id),
                        str(human_review_evidence_id),
                    ),
                ).fetchall()
        except (sqlite3.Error, PersistenceError) as exc:
            raise EvidenceLedgerError(
                "EVIDENCE.PERSISTENCE_FAILED",
                "Completion evidence could not be verified against durable storage.",
            ) from exc
        if len(rows) != 2:
            return False
        records = {
            UUID(row["evidence_id"]): (
                EvidenceType(row["evidence_type"]),
                EvidenceVerificationStatus(row["verification_status"]),
                EvidenceRecord.model_validate_json(row["record_json"]),
            )
            for row in rows
        }
        validation = records.get(validation_evidence_id)
        human_review = records.get(human_review_evidence_id)
        if validation is None or human_review is None:
            return False
        validation_type, validation_status, validation_record = validation
        human_type, human_status, human_record = human_review
        return (
            validation_type == EvidenceType.TOOL
            and validation_status == EvidenceVerificationStatus.VERIFIED
            and validation_record.structured_result.get("validation_status") == "PASSED"
            and human_type == EvidenceType.HUMAN
            and human_status == EvidenceVerificationStatus.VERIFIED
            and human_record.structured_result.get("decision") in {"APPROVED", "ACCEPTED"}
        )
