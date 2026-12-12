"""SQLite persistence primitives for the deterministic EarthTrace foundation."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Callable, Iterator
from uuid import uuid4


DEFAULT_DATABASE_PATH = Path(__file__).resolve().parents[1] / "data" / "earthtrace.sqlite3"
_BUSY_TIMEOUT_MS = 10_000


class PersistenceError(RuntimeError):
    """Raised when durable foundation storage cannot be used safely."""


_SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS investigations (
    investigation_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 0),
    metadata_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS state_transitions (
    transition_id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
    actor TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    previous_state TEXT NOT NULL,
    next_state TEXT NOT NULL,
    reason TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    validation_evidence_id TEXT,
    human_review_evidence_id TEXT,
    UNIQUE (investigation_id, version)
);

CREATE TABLE IF NOT EXISTS evidence_records (
    evidence_id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
    evidence_type TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    record_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_relationships (
    source_evidence_id TEXT NOT NULL REFERENCES evidence_records(evidence_id),
    target_evidence_id TEXT NOT NULL REFERENCES evidence_records(evidence_id),
    relationship_type TEXT NOT NULL,
    PRIMARY KEY (source_evidence_id, target_evidence_id, relationship_type),
    CHECK (source_evidence_id != target_evidence_id)
);

CREATE TABLE IF NOT EXISTS audit_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
    timestamp TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    event_type TEXT NOT NULL,
    action_id TEXT,
    event_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
    action_id TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    action_type TEXT NOT NULL,
    canonical_parameters_json TEXT NOT NULL,
    decision TEXT NOT NULL,
    reviewer_identity TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_executions (
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
    action_id TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    approval_id TEXT NOT NULL REFERENCES approvals(approval_id),
    status TEXT NOT NULL CHECK (status IN ('DISPATCHING', 'COMPLETED', 'UNKNOWN')),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    error_code TEXT,
    PRIMARY KEY (investigation_id, action_id),
    UNIQUE (approval_id)
);

CREATE TRIGGER IF NOT EXISTS evidence_records_no_update
BEFORE UPDATE ON evidence_records
BEGIN
    SELECT RAISE(ABORT, 'evidence records are append-only');
END;

CREATE TRIGGER IF NOT EXISTS evidence_records_no_delete
BEFORE DELETE ON evidence_records
BEGIN
    SELECT RAISE(ABORT, 'evidence records are append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit events are append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit events are append-only');
END;

CREATE TRIGGER IF NOT EXISTS state_transitions_no_update
BEFORE UPDATE ON state_transitions
BEGIN
    SELECT RAISE(ABORT, 'state transitions are append-only');
END;

CREATE TRIGGER IF NOT EXISTS state_transitions_no_delete
BEFORE DELETE ON state_transitions
BEGIN
    SELECT RAISE(ABORT, 'state transitions are append-only');
END;

CREATE TRIGGER IF NOT EXISTS evidence_relationships_same_investigation
BEFORE INSERT ON evidence_relationships
WHEN (
    SELECT investigation_id FROM evidence_records
    WHERE evidence_id = NEW.source_evidence_id
) != (
    SELECT investigation_id FROM evidence_records
    WHERE evidence_id = NEW.target_evidence_id
)
BEGIN
    SELECT RAISE(ABORT, 'evidence relationships cannot cross investigations');
END;

CREATE TRIGGER IF NOT EXISTS evidence_relationships_no_update
BEFORE UPDATE ON evidence_relationships
BEGIN
    SELECT RAISE(ABORT, 'evidence relationships are append-only');
END;

CREATE TRIGGER IF NOT EXISTS evidence_relationships_no_delete
BEFORE DELETE ON evidence_relationships
BEGIN
    SELECT RAISE(ABORT, 'evidence relationships are append-only');
END;

CREATE TRIGGER IF NOT EXISTS approvals_no_update
BEFORE UPDATE ON approvals
BEGIN
    SELECT RAISE(ABORT, 'approval decisions are append-only');
END;

CREATE TRIGGER IF NOT EXISTS approvals_no_delete
BEFORE DELETE ON approvals
BEGIN
    SELECT RAISE(ABORT, 'approval decisions are append-only');
END;
"""

_SCHEMA_V2_SQL = """
CREATE TRIGGER IF NOT EXISTS action_executions_valid_transition
BEFORE UPDATE ON action_executions
WHEN OLD.status != 'DISPATCHING'
    OR NEW.status NOT IN ('COMPLETED', 'UNKNOWN')
    OR NEW.investigation_id IS NOT OLD.investigation_id
    OR NEW.action_id IS NOT OLD.action_id
    OR NEW.action_hash IS NOT OLD.action_hash
    OR NEW.approval_id IS NOT OLD.approval_id
    OR NEW.started_at IS NOT OLD.started_at
BEGIN
    SELECT RAISE(ABORT, 'invalid action execution status transition');
END;

CREATE TRIGGER IF NOT EXISTS action_executions_no_delete
BEFORE DELETE ON action_executions
BEGIN
    SELECT RAISE(ABORT, 'action execution reservations are append-only');
END;
"""

_SCHEMA_V3_SQL = """
CREATE TABLE IF NOT EXISTS operation_executions (
    operation_key TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
    operation_type TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('IN_PROGRESS', 'COMPLETED', 'FAILED', 'UNKNOWN')),
    attempt_count INTEGER NOT NULL CHECK (attempt_count >= 1),
    result_json TEXT,
    error_code TEXT,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_checkpoints (
    investigation_id TEXT PRIMARY KEY REFERENCES investigations(investigation_id),
    run_id TEXT NOT NULL,
    status TEXT NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1)),
    cancellation_reason TEXT,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _execute_migration_script(connection: sqlite3.Connection, script: str) -> None:
    statement = ""
    for line in script.splitlines():
        statement += line + "\n"
        if sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ""
    if statement.strip():
        raise PersistenceError("A database migration contains an incomplete SQL statement.")


def _create_schema_v1(connection: sqlite3.Connection) -> None:
    _execute_migration_script(connection, _SCHEMA_V1_SQL)


def _harden_execution_status_v2(connection: sqlite3.Connection) -> None:
    _execute_migration_script(connection, _SCHEMA_V2_SQL)


def _add_reliability_and_workflow_tables_v3(connection: sqlite3.Connection) -> None:
    _execute_migration_script(connection, _SCHEMA_V3_SQL)


_Migration = Callable[[sqlite3.Connection], None]
_MIGRATIONS: tuple[tuple[int, _Migration], ...] = (
    (1, _create_schema_v1),
    (2, _harden_execution_status_v2),
    (3, _add_reliability_and_workflow_tables_v3),
)


def _apply_migrations(
    connection: sqlite3.Connection,
    migrations: tuple[tuple[int, _Migration], ...],
) -> None:
    versions = tuple(version for version, _ in migrations)
    if versions != tuple(range(1, len(versions) + 1)):
        raise PersistenceError("Database migrations must be uniquely ordered and contiguous from version 1.")

    latest_version = versions[-1] if versions else 0
    while True:
        try:
            connection.execute("BEGIN IMMEDIATE")
            current_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if current_version > latest_version:
                raise PersistenceError(
                    "The EarthTrace database schema is newer than this application."
                )
            if current_version == latest_version:
                connection.commit()
                return

            next_version = current_version + 1
            migration = migrations[next_version - 1][1]
            migration(connection)
            connection.execute(f"PRAGMA user_version = {next_version}")
            connection.commit()
        except PersistenceError:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            failed_version = current_version + 1 if "current_version" in locals() else "unknown"
            raise PersistenceError(
                f"Database migration to version {failed_version} failed and was rolled back."
            ) from exc


class SQLiteDatabase:
    """Small transaction boundary shared by foundation services.

    File-backed instances persist across process restarts. ``:memory:`` uses a
    shared-cache database retained for the lifetime of this instance and is
    intended for isolated tests only. Each numbered schema migration commits
    atomically and can be retried if a later migration fails.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        selected_path = str(path or DEFAULT_DATABASE_PATH)
        self._lock = RLock()
        self._busy_timeout_ms = _BUSY_TIMEOUT_MS
        self._memory = selected_path == ":memory:"
        self._closed = False
        if self._memory:
            self._database_uri = f"file:earthtrace-{uuid4()}?mode=memory&cache=shared"
            self._keeper = self._connect()
            self._initialize_schema(self._keeper)
        else:
            database_path = Path(selected_path).expanduser().resolve()
            database_path.parent.mkdir(parents=True, exist_ok=True)
            self._database_uri = str(database_path)
            self._keeper = None
            connection = self._connect()
            try:
                self._initialize_schema(connection)
            finally:
                connection.close()

    def _connect(self) -> sqlite3.Connection:
        if self._closed:
            raise PersistenceError("The SQLite database is closed.")
        connection = sqlite3.connect(
            self._database_uri,
            timeout=self._busy_timeout_ms / 1000,
            isolation_level=None,
            uri=self._memory,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
        return connection

    @staticmethod
    def _initialize_schema(connection: sqlite3.Connection) -> None:
        if connection.execute("PRAGMA database_list").fetchone()[2]:
            connection.execute("PRAGMA journal_mode = WAL")
        _apply_migrations(connection, _MIGRATIONS)

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        """Yield a connection with an explicit commit/rollback boundary."""
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield connection
                connection.commit()
            except sqlite3.OperationalError as exc:
                connection.rollback()
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    raise PersistenceError(
                        "The SQLite database remained locked until the configured busy timeout."
                    ) from exc
                raise
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def close(self) -> None:
        """Close the retained shared-memory anchor, if any."""
        with self._lock:
            if self._keeper is not None:
                self._keeper.close()
                self._keeper = None
            self._closed = True
