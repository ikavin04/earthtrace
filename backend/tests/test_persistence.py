import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from services.audit import AuditEventService
from services.persistence import (
    PersistenceError,
    SQLiteDatabase,
    _create_schema_v1,
    _harden_execution_status_v2,
)
from shared.contracts import AuditActorType, AuditEvent, AuditEventType


def create_version_one_database(path: Path) -> tuple[str, str]:
    investigation_id = str(uuid4())
    metadata_json = '{"status":"CREATED","preserve":"this"}'
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        _create_schema_v1(connection)
        connection.execute("PRAGMA user_version = 1")
        connection.execute(
            """
            INSERT INTO investigations (
                investigation_id, status, version, metadata_json, updated_at
            ) VALUES (?, 'CREATED', 0, ?, '2026-01-01T00:00:00+00:00')
            """,
            (investigation_id, metadata_json),
        )
        connection.commit()
    finally:
        connection.close()
    return investigation_id, metadata_json


class SQLiteMigrationTests(unittest.TestCase):
    def test_fresh_database_applies_schema_and_passes_integrity_checks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "fresh.sqlite3"
            database = SQLiteDatabase(path)
            try:
                with database.transaction(write=False) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
                    self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    tables = {
                        row["name"]
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type = 'table'"
                        ).fetchall()
                    }
                    triggers = {
                        row["name"]
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                        ).fetchall()
                    }
                self.assertIn("operation_executions", tables)
                self.assertIn("workflow_checkpoints", tables)
                self.assertIn("action_executions_valid_transition", triggers)
                self.assertIn("action_executions_no_delete", triggers)
            finally:
                database.close()

    def test_existing_version_one_database_upgrades_without_losing_records(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "version-one.sqlite3"
            investigation_id, metadata_json = create_version_one_database(path)
            database = SQLiteDatabase(path)
            try:
                with database.transaction(write=False) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
                    row = connection.execute(
                        "SELECT metadata_json FROM investigations WHERE investigation_id = ?",
                        (investigation_id,),
                    ).fetchone()
                    self.assertEqual(row["metadata_json"], metadata_json)
                    self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertIsNotNone(
                        connection.execute(
                            "SELECT 1 FROM sqlite_master WHERE type = 'trigger' "
                            "AND name = 'action_executions_valid_transition'"
                        ).fetchone()
                    )
            finally:
                database.close()

    def test_existing_version_two_upgrades_to_three_and_repeated_init_is_idempotent(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "version-two.sqlite3"
            investigation_id, metadata_json = create_version_one_database(path)
            connection = sqlite3.connect(path, isolation_level=None)
            try:
                connection.execute("BEGIN IMMEDIATE")
                _harden_execution_status_v2(connection)
                connection.execute("PRAGMA user_version = 2")
                connection.commit()
            finally:
                connection.close()

            for _ in range(2):
                database = SQLiteDatabase(path)
                try:
                    with database.transaction(write=False) as conn:
                        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
                        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                        row = conn.execute(
                            "SELECT metadata_json FROM investigations WHERE investigation_id = ?",
                            (investigation_id,),
                        ).fetchone()
                        self.assertEqual(row["metadata_json"], metadata_json)
                        tables = {
                            r["name"]
                            for r in conn.execute(
                                "SELECT name FROM sqlite_master WHERE type = 'table'"
                            ).fetchall()
                        }
                        self.assertIn("operation_executions", tables)
                        self.assertIn("workflow_checkpoints", tables)
                finally:
                    database.close()


    def test_failed_migration_rolls_back_its_changes_and_keeps_version_one_data(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "migration-failure.sqlite3"
            investigation_id, metadata_json = create_version_one_database(path)

            def failing_v2(connection: sqlite3.Connection) -> None:
                connection.execute("CREATE TABLE migration_partial (id INTEGER PRIMARY KEY)")
                raise RuntimeError("intentional test migration failure")

            with patch(
                "services.persistence._MIGRATIONS",
                ((1, _create_schema_v1), (2, failing_v2)),
            ):
                with self.assertRaises(PersistenceError):
                    SQLiteDatabase(path)

            connection = sqlite3.connect(path)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                row = connection.execute(
                    "SELECT metadata_json FROM investigations WHERE investigation_id = ?",
                    (investigation_id,),
                ).fetchone()
                self.assertEqual(row[0], metadata_json)
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'migration_partial'"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_database_from_unsupported_future_version_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "future.sqlite3"
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA user_version = 99")
            connection.close()
            with self.assertRaisesRegex(PersistenceError, "newer than this application"):
                SQLiteDatabase(path)

    def test_execution_status_transitions_and_reservations_are_database_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = SQLiteDatabase(Path(temporary_directory) / "execution-state.sqlite3")
            try:
                execution_ids = []
                with database.transaction() as connection:
                    for terminal_status in ("COMPLETED", "UNKNOWN"):
                        investigation_id = str(uuid4())
                        action_id = str(uuid4())
                        approval_id = str(uuid4())
                        connection.execute(
                            "INSERT INTO investigations VALUES (?, 'CREATED', 0, '{}', 'now')",
                            (investigation_id,),
                        )
                        connection.execute(
                            """
                            INSERT INTO approvals VALUES (
                                ?, ?, ?, 'hash', 'action', '{}', 'APPROVED',
                                'reviewer', 'now', 'later'
                            )
                            """,
                            (approval_id, investigation_id, action_id),
                        )
                        connection.execute(
                            """
                            INSERT INTO action_executions (
                                investigation_id, action_id, action_hash, approval_id,
                                status, started_at
                            ) VALUES (?, ?, 'hash', ?, 'DISPATCHING', 'now')
                            """,
                            (investigation_id, action_id, approval_id),
                        )
                        connection.execute(
                            """
                            UPDATE action_executions
                            SET status = ?, completed_at = 'later'
                            WHERE investigation_id = ? AND action_id = ?
                            """,
                            (terminal_status, investigation_id, action_id),
                        )
                        execution_ids.append((investigation_id, action_id))

                with database.transaction() as connection:
                    for investigation_id, action_id in execution_ids:
                        with self.assertRaisesRegex(
                            sqlite3.IntegrityError, "invalid action execution status transition"
                        ):
                            connection.execute(
                                """
                                UPDATE action_executions SET status = 'DISPATCHING'
                                WHERE investigation_id = ? AND action_id = ?
                                """,
                                (investigation_id, action_id),
                            )
                        with self.assertRaisesRegex(
                            sqlite3.IntegrityError, "invalid action execution status transition"
                        ):
                            connection.execute(
                                """
                                UPDATE action_executions SET error_code = 'overwritten'
                                WHERE investigation_id = ? AND action_id = ?
                                """,
                                (investigation_id, action_id),
                            )
                        with self.assertRaisesRegex(
                            sqlite3.IntegrityError, "action execution reservations are append-only"
                        ):
                            connection.execute(
                                "DELETE FROM action_executions "
                                "WHERE investigation_id = ? AND action_id = ?",
                                (investigation_id, action_id),
                            )
            finally:
                database.close()


class SQLiteConcurrencyTests(unittest.TestCase):
    def test_locked_write_fails_cleanly_and_succeeds_after_lock_release(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "locked.sqlite3"
            first_database = SQLiteDatabase(path)
            investigation_id = uuid4()
            with first_database.transaction() as connection:
                connection.execute(
                    "INSERT INTO investigations VALUES (?, 'CREATED', 0, '{}', 'now')",
                    (str(investigation_id),),
                )
            with patch("services.persistence._BUSY_TIMEOUT_MS", 50):
                second_database = SQLiteDatabase(path)
            event = AuditEvent(
                investigation_id=investigation_id,
                actor="test",
                actor_type=AuditActorType.SYSTEM,
                event_type=AuditEventType.AGENT_DECISION,
                timestamp=datetime.now(timezone.utc),
            )
            audit = AuditEventService(second_database)
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with first_database.transaction():
                        attempt = pool.submit(audit.append, event)
                        with self.assertRaises(PersistenceError):
                            attempt.result(timeout=3)
                audit.append(event)
                self.assertEqual(
                    len(audit.list_for_investigation(investigation_id)),
                    1,
                )
            finally:
                second_database.close()
                first_database.close()

    def test_concurrent_workflow_checkpoint_updates_preserve_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "checkpoints.sqlite3"
            first_db = SQLiteDatabase(path)
            second_db = SQLiteDatabase(path)
            investigation_id = str(uuid4())
            with first_db.transaction() as connection:
                connection.execute(
                    "INSERT INTO investigations VALUES (?, 'EXECUTING', 1, '{}', 'now')",
                    (investigation_id,),
                )

            def write_checkpoint(db: SQLiteDatabase, idx: int) -> None:
                with db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO workflow_checkpoints (
                            investigation_id, run_id, status, cancelled, cancellation_reason,
                            state_json, updated_at
                        ) VALUES (?, ?, 'EXECUTING', 0, NULL, ?, ?)
                        ON CONFLICT(investigation_id) DO UPDATE SET
                            run_id = excluded.run_id,
                            state_json = excluded.state_json,
                            updated_at = excluded.updated_at
                        """,
                        (investigation_id, f"run-{idx}", f'{{"step":{idx}}}', f"t-{idx}"),
                    )

            try:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futures = [
                        pool.submit(
                            write_checkpoint,
                            first_db if i % 2 == 0 else second_db,
                            i,
                        )
                        for i in range(8)
                    ]
                    for f in futures:
                        f.result(timeout=5)
                with first_db.transaction(write=False) as conn:
                    row = conn.execute(
                        "SELECT count(*) AS cnt FROM workflow_checkpoints WHERE investigation_id = ?",
                        (investigation_id,),
                    ).fetchone()
                    self.assertEqual(row["cnt"], 1)
                    self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                second_db.close()
                first_db.close()
