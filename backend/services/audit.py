"""Durable, append-only audit event service."""

import json
import re
import sqlite3
from uuid import UUID

from shared.contracts import AuditEvent

from .persistence import PersistenceError, SQLiteDatabase


_SENSITIVE_KEY = re.compile(
    r"(?:secret|password|credential|api[_-]?key|access[_-]?token|authorization(?:[_-]header)?)$",
    re.IGNORECASE,
)


class AuditEventError(RuntimeError):
    """Raised when an audit event cannot be validated or persisted."""


class AuditEventService:
    """Append and query durable audit events; updates and deletes are blocked in SQLite."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def append(self, event: AuditEvent) -> AuditEvent:
        safe_event = self._redact_sensitive_details(event)
        try:
            with self._database.transaction() as connection:
                self.append_in_transaction(connection, safe_event)
        except sqlite3.IntegrityError as exc:
            raise AuditEventError("Audit event references missing records or duplicates an event ID.") from exc
        except PersistenceError:
            raise
        return safe_event

    @staticmethod
    def append_in_transaction(connection: sqlite3.Connection, event: AuditEvent) -> None:
        event = AuditEventService._redact_sensitive_details(event)
        for evidence_id in event.evidence_ids:
            row = connection.execute(
                "SELECT 1 FROM evidence_records WHERE evidence_id = ? AND investigation_id = ?",
                (str(evidence_id), str(event.investigation_id)),
            ).fetchone()
            if row is None:
                raise AuditEventError(
                    "Audit evidence references must resolve within the same investigation."
                )
        timestamp = event.timestamp.isoformat()
        connection.execute(
            """
            INSERT INTO audit_events (
                event_id, investigation_id, timestamp, actor, actor_type,
                event_type, action_id, event_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(event.event_id),
                str(event.investigation_id),
                timestamp,
                event.actor,
                event.actor_type.value,
                event.event_type.value,
                str(event.action_id) if event.action_id else None,
                event.model_dump_json(),
            ),
        )

    def list_for_investigation(
        self,
        investigation_id: UUID,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[AuditEvent, ...]:
        if limit < 1 or limit > 1000 or offset < 0:
            raise ValueError("limit must be between 1 and 1000 and offset must be non-negative.")
        try:
            with self._database.transaction(write=False) as connection:
                rows = connection.execute(
                    """
                    SELECT event_json FROM audit_events
                    WHERE investigation_id = ?
                    ORDER BY sequence LIMIT ? OFFSET ?
                    """,
                    (str(investigation_id), limit, offset),
                ).fetchall()
        except (sqlite3.Error, PersistenceError) as exc:
            raise AuditEventError("Audit history could not be read from durable storage.") from exc
        return tuple(AuditEvent.model_validate_json(row["event_json"]) for row in rows)

    @staticmethod
    def _redact_sensitive_details(event: AuditEvent) -> AuditEvent:
        def redact(value: object) -> object:
            if isinstance(value, dict):
                return {
                    key: "[REDACTED]" if _SENSITIVE_KEY.search(key) else redact(item)
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [redact(item) for item in value]
            return value

        details = redact(event.details)
        return event.model_copy(update={"details": json.loads(json.dumps(details))})
