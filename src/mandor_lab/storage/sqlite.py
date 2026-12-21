"""SQLite-backed persistence with explicit concurrency and idempotency semantics."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from mandor_lab.domain.errors import DomainError, ErrorCode

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class IdempotencyResult:
    """Result returned by an idempotent command, including replay information."""

    result: Any
    replayed: bool


@dataclass(frozen=True)
class Lease:
    """A lease owner and its monotonically increasing fencing token."""

    lease_id: str
    project_id: str
    resource_type: str
    resource_id: str
    owner_id: str
    fencing_token: int
    expires_at: str


MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS projects (
            project_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            state TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            created_at TEXT NOT NULL,
            UNIQUE (project_id, task_id)
        );

        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            task_id TEXT NOT NULL,
            workflow_id TEXT NOT NULL,
            workflow_version TEXT NOT NULL,
            engine_id TEXT NOT NULL,
            engine_version TEXT NOT NULL,
            config_revision_id TEXT NOT NULL,
            state TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            created_at TEXT NOT NULL,
            UNIQUE (project_id, run_id),
            FOREIGN KEY (project_id, task_id)
                REFERENCES tasks(project_id, task_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS steps (
            step_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            role TEXT NOT NULL,
            state TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            UNIQUE (project_id, step_id),
            FOREIGN KEY (project_id, run_id)
                REFERENCES runs(project_id, run_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS attempts (
            attempt_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            runner_id TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            state TEXT NOT NULL,
            lease_id TEXT,
            fencing_token INTEGER NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
            external_handle TEXT,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            UNIQUE (project_id, attempt_id),
            UNIQUE (project_id, idempotency_key),
            FOREIGN KEY (project_id, run_id)
                REFERENCES runs(project_id, run_id) ON DELETE CASCADE,
            FOREIGN KEY (project_id, step_id)
                REFERENCES steps(project_id, step_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS leases (
            lease_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            fencing_token INTEGER NOT NULL CHECK (fencing_token > 0),
            expires_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            created_at TEXT NOT NULL,
            UNIQUE (project_id, resource_type, resource_id),
            UNIQUE (project_id, resource_type, resource_id, fencing_token)
        );

        CREATE TABLE IF NOT EXISTS gates (
            gate_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            required_role TEXT NOT NULL,
            state TEXT NOT NULL,
            reviewer_actor_id TEXT,
            required_artifacts_json TEXT NOT NULL DEFAULT '[]',
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            UNIQUE (project_id, gate_id),
            FOREIGN KEY (project_id, run_id)
                REFERENCES runs(project_id, run_id) ON DELETE CASCADE,
            FOREIGN KEY (project_id, step_id)
                REFERENCES steps(project_id, step_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS reviews (
            review_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            reviewer_actor_id TEXT NOT NULL,
            decision TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE (project_id, review_id),
            FOREIGN KEY (project_id, run_id)
                REFERENCES runs(project_id, run_id) ON DELETE CASCADE,
            FOREIGN KEY (project_id, step_id)
                REFERENCES steps(project_id, step_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS artifacts (
            artifact_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            digest TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
            media_type TEXT NOT NULL,
            backend TEXT NOT NULL,
            uri TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (project_id, digest),
            UNIQUE (project_id, artifact_id)
        );

        CREATE TABLE IF NOT EXISTS publish_operations (
            publish_operation_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            task_id TEXT NOT NULL,
            reviewed_head TEXT NOT NULL,
            target_repository_role TEXT NOT NULL,
            target_ref TEXT NOT NULL,
            strategy TEXT NOT NULL,
            policy_revision TEXT NOT NULL,
            state TEXT NOT NULL,
            observed_target_head TEXT,
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            UNIQUE (project_id, publish_operation_id),
            FOREIGN KEY (project_id, task_id)
                REFERENCES tasks(project_id, task_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS idempotency_records (
            idempotency_id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            command_name TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            UNIQUE (project_id, command_name, idempotency_key)
        );

        CREATE TABLE IF NOT EXISTS outbox_events (
            event_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            available_at TEXT NOT NULL,
            published_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            UNIQUE (project_id, event_id)
        );

        CREATE TABLE IF NOT EXISTS outbox_deliveries (
            delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL REFERENCES outbox_events(event_id) ON DELETE CASCADE,
            consumer_id TEXT NOT NULL,
            delivered_at TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts > 0),
            UNIQUE (event_id, consumer_id)
        );

        CREATE TABLE IF NOT EXISTS audit_records (
            audit_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            action TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE (project_id, audit_id)
        );

        CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            state TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            lease_id TEXT,
            fencing_token INTEGER NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
            UNIQUE (project_id, job_id)
        );

        CREATE TABLE IF NOT EXISTS dead_letters (
            dead_letter_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            job_id TEXT,
            reason TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE (project_id, dead_letter_id),
            FOREIGN KEY (project_id, job_id)
                REFERENCES jobs(project_id, job_id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_tasks_project_state
            ON tasks(project_id, state);
        CREATE INDEX IF NOT EXISTS idx_runs_project_state
            ON runs(project_id, state);
        CREATE INDEX IF NOT EXISTS idx_attempts_project_state
            ON attempts(project_id, state);
        CREATE INDEX IF NOT EXISTS idx_leases_expiry
            ON leases(project_id, expires_at);
        CREATE INDEX IF NOT EXISTS idx_outbox_available
            ON outbox_events(project_id, published_at, available_at);
        CREATE INDEX IF NOT EXISTS idx_jobs_schedule
            ON jobs(project_id, state, scheduled_at);
        """,
    ),
    (
        2,
        """
        CREATE TABLE IF NOT EXISTS recovery_records (
            recovery_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            state TEXT NOT NULL,
            reason TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (project_id, recovery_id)
        );

        CREATE INDEX IF NOT EXISTS idx_recovery_project_state
            ON recovery_records(project_id, state);
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS project_quota_policies (
            project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
            max_concurrency INTEGER NOT NULL CHECK (max_concurrency >= 0),
            max_artifact_bytes INTEGER NOT NULL CHECK (max_artifact_bytes >= 0),
            max_retention_seconds INTEGER NOT NULL CHECK (max_retention_seconds >= 0),
            max_queue_depth INTEGER NOT NULL CHECK (max_queue_depth >= 0)
        );

        CREATE TABLE IF NOT EXISTS project_quota_usage (
            project_id TEXT NOT NULL REFERENCES project_quota_policies(project_id) ON DELETE CASCADE,
            quota TEXT NOT NULL CHECK (quota IN (
                'concurrency', 'artifact_bytes', 'retention_seconds', 'queue_depth'
            )),
            used INTEGER NOT NULL CHECK (used >= 0),
            PRIMARY KEY (project_id, quota)
        );

        CREATE TABLE IF NOT EXISTS project_quota_receipts (
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            key_fingerprint TEXT NOT NULL,
            request_fingerprint TEXT NOT NULL,
            decision TEXT NOT NULL CHECK (decision IN (
                'configured', 'reserved', 'quota_exceeded', 'policy_below_usage', 'policy_unconfigured'
            )),
            PRIMARY KEY (project_id, key_fingerprint)
        );
        """,
    ),
    (
        4,
        """
        CREATE TABLE IF NOT EXISTS project_config_revisions (
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            revision_id TEXT NOT NULL CHECK (revision_id <> 'default'),
            version INTEGER NOT NULL CHECK (version > 0),
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            was_active INTEGER NOT NULL DEFAULT 0 CHECK (was_active IN (0, 1)),
            PRIMARY KEY (project_id, revision_id),
            UNIQUE (project_id, version)
        );

        CREATE TABLE IF NOT EXISTS project_config_active (
            project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
            revision_id TEXT NOT NULL,
            generation INTEGER NOT NULL CHECK (generation > 0),
            FOREIGN KEY (project_id, revision_id)
                REFERENCES project_config_revisions(project_id, revision_id) ON DELETE CASCADE
        );
        """,
    ),
)

_TABLE_PRIMARY_KEYS: dict[str, str] = {
    "projects": "project_id",
    "tasks": "task_id",
    "runs": "run_id",
    "steps": "step_id",
    "attempts": "attempt_id",
    "leases": "lease_id",
    "gates": "gate_id",
    "reviews": "review_id",
    "artifacts": "artifact_id",
    "publish_operations": "publish_operation_id",
    "outbox_events": "event_id",
    "audit_records": "audit_id",
    "jobs": "job_id",
    "dead_letters": "dead_letter_id",
    "recovery_records": "recovery_id",
}
_FENCED_TABLES = {"attempts", "jobs"}
_ALLOWED_UPDATE_COLUMNS: dict[str, set[str]] = {
    table: {
        "name", "title", "state", "workflow_id", "workflow_version", "engine_id",
        "engine_version", "config_revision_id", "kind", "role", "runner_id", "actor_id",
        "lease_id", "fencing_token", "external_handle", "required_role", "reviewer_actor_id",
        "required_artifacts_json", "reviewed_head", "target_repository_role", "target_ref",
        "strategy", "policy_revision", "observed_target_head", "scheduled_at",
    }
    for table in _TABLE_PRIMARY_KEYS
}
_ALLOWED_UPDATE_COLUMNS["projects"].add("name")
_ALLOWED_UPDATE_COLUMNS["tasks"].add("title")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: datetime | None = None) -> str:
    current = value or _utc_now()
    return current.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _payload_hash(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


class SQLiteStore:
    """A small, explicit SQLite unit-of-work used by command handlers."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @classmethod
    def open(cls, path: str | Path = ":memory:") -> SQLiteStore:
        """Open a database and apply all repeatable migrations."""

        connection = sqlite3.connect(
            str(path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        store = cls(connection)
        store.migrate()
        return store

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Run a unit of work atomically and roll back every exception."""

        if self._connection.in_transaction:
            raise RuntimeError("Nested transactions are not supported")
        self._connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield self._connection
        except BaseException:
            self._connection.rollback()
            raise
        else:
            self._connection.commit()

    def migrate(self) -> None:
        """Apply migrations exactly once, safely on a fresh or existing database."""

        with self.transaction(immediate=True) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied = {
                row["version"]
                for row in connection.execute("SELECT version FROM schema_migrations")
            }
            for version, statement in MIGRATIONS:
                if version in applied:
                    continue
                for raw_statement in statement.split(";"):
                    sql = raw_statement.strip()
                    if sql:
                        connection.execute(sql)
                connection.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (version, _timestamp()),
                )

    def create_project(self, project_id: str, name: str) -> None:
        with self.transaction(immediate=True) as connection:
            connection.execute(
                "INSERT INTO projects(project_id, name, created_at) VALUES (?, ?, ?)",
                (project_id, name, _timestamp()),
            )

    def create_task(
        self,
        task_id: str,
        project_id: str,
        title: str,
        *,
        state: str = "ready",
    ) -> None:
        with self.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO tasks(task_id, project_id, title, state, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (task_id, project_id, title, state, _timestamp()),
            )

    def create_run(
        self,
        run_id: str,
        project_id: str,
        task_id: str,
        *,
        workflow_id: str = "default",
        workflow_version: str = "1",
        engine_id: str = "builtin",
        engine_version: str = "1",
        config_revision_id: str = "default",
        state: str = "pending",
    ) -> None:
        with self.transaction(immediate=True) as connection:
            self._insert_run(
                connection, run_id, project_id, task_id, workflow_id=workflow_id,
                workflow_version=workflow_version, engine_id=engine_id,
                engine_version=engine_version, config_revision_id=config_revision_id, state=state,
            )

    @staticmethod
    def _insert_run(
        connection: sqlite3.Connection,
        run_id: str,
        project_id: str,
        task_id: str,
        *,
        workflow_id: str,
        workflow_version: str,
        engine_id: str,
        engine_version: str,
        config_revision_id: str,
        state: str,
    ) -> None:
        """Insert one run in the caller's existing write transaction."""
        connection.execute(
            """
            INSERT INTO runs(
                run_id, project_id, task_id, workflow_id, workflow_version,
                engine_id, engine_version, config_revision_id, state, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                project_id,
                task_id,
                workflow_id,
                workflow_version,
                engine_id,
                engine_version,
                config_revision_id,
                state,
                _timestamp(),
            ),
        )

    def create_step(
        self,
        step_id: str,
        project_id: str,
        run_id: str,
        *,
        kind: str = "implement",
        role: str = "worker",
        state: str = "pending",
    ) -> None:
        with self.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO steps(step_id, project_id, run_id, kind, role, state)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (step_id, project_id, run_id, kind, role, state),
            )

    def create_job(
        self,
        job_id: str,
        project_id: str,
        *,
        kind: str = "test",
        state: str = "pending",
        scheduled_at: datetime | None = None,
    ) -> None:
        with self.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO jobs(job_id, project_id, kind, state, scheduled_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (job_id, project_id, kind, state, _timestamp(scheduled_at)),
            )

    def create_attempt(
        self,
        attempt_id: str,
        project_id: str,
        run_id: str,
        step_id: str,
        *,
        runner_id: str = "runner",
        actor_id: str = "actor",
        idempotency_key: str | None = None,
        state: str = "pending",
    ) -> None:
        with self.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO attempts(
                    attempt_id, project_id, run_id, step_id, runner_id, actor_id,
                    idempotency_key, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    project_id,
                    run_id,
                    step_id,
                    runner_id,
                    actor_id,
                    idempotency_key or attempt_id,
                    state,
                ),
            )

    def fetch_one(self, table: str, row_id: str) -> sqlite3.Row | None:
        """Fetch a row by its canonical primary key."""

        key = _TABLE_PRIMARY_KEYS.get(table)
        if key is None:
            raise ValueError(f"Unsupported table: {table}")
        return self._connection.execute(
            f"SELECT * FROM {table} WHERE {key} = ?", (row_id,)
        ).fetchone()

    def compare_and_set(
        self,
        table: str,
        row_id: str,
        expected_version: int,
        updates: Mapping[str, Any],
        *,
        project_id: str | None = None,
    ) -> int:
        """Apply an optimistic update and raise conflict for a stale version."""

        return self._compare_and_set(
            table,
            row_id,
            expected_version,
            updates,
            project_id=project_id,
            fencing_token=None,
            error_code=ErrorCode.CONFLICT,
        )

    def fenced_compare_and_set(
        self,
        table: str,
        row_id: str,
        expected_version: int,
        fencing_token: int,
        updates: Mapping[str, Any],
        *,
        project_id: str | None = None,
        now: datetime | None = None,
        before_write: Callable[[sqlite3.Connection], None] | None = None,
    ) -> int:
        """Apply an update only when both version and fencing token are current."""

        if table not in _FENCED_TABLES:
            raise ValueError(f"Table does not support fencing: {table}")
        return self._compare_and_set(
            table,
            row_id,
            expected_version,
            updates,
            project_id=project_id,
            fencing_token=fencing_token,
            error_code=ErrorCode.LEASE_LOST,
            lease_check_at=now,
            before_write=before_write,
        )

    def _compare_and_set(
        self,
        table: str,
        row_id: str,
        expected_version: int,
        updates: Mapping[str, Any],
        *,
        project_id: str | None,
        fencing_token: int | None,
        error_code: ErrorCode,
        lease_check_at: datetime | None = None,
        before_write: Callable[[sqlite3.Connection], None] | None = None,
    ) -> int:
        key = _TABLE_PRIMARY_KEYS.get(table)
        allowed = _ALLOWED_UPDATE_COLUMNS.get(table)
        if key is None or allowed is None:
            raise ValueError(f"Unsupported table: {table}")
        if not updates:
            raise ValueError("At least one update is required")
        invalid = set(updates) - allowed
        if invalid:
            raise ValueError(f"Unsupported update columns: {sorted(invalid)}")
        if "version" in updates:
            raise ValueError("Version is managed by compare_and_set")
        assignments = ", ".join(f"{column} = ?" for column in updates)
        parameters: list[Any] = list(updates.values())
        parameters.extend([row_id, expected_version])
        predicates = [f"{key} = ?", "version = ?"]
        if project_id is not None:
            predicates.append("project_id = ?")
            parameters.append(project_id)
        if fencing_token is not None:
            predicates.append("fencing_token = ?")
            parameters.append(fencing_token)
        sql = (
            f"UPDATE {table} SET {assignments}, version = version + 1 "
            f"WHERE {' AND '.join(predicates)}"
        )
        with self.transaction(immediate=True) as connection:
            if before_write is not None:
                before_write(connection)
            if fencing_token is not None:
                fenced_row = connection.execute(
                    f"SELECT project_id, lease_id FROM {table} WHERE {key} = ?",
                    (row_id,),
                ).fetchone()
                scoped_project = project_id or (fenced_row["project_id"] if fenced_row else None)
                lease_row = None
                if fenced_row is not None and scoped_project is not None:
                    if fenced_row["lease_id"]:
                        lease_row = connection.execute(
                            "SELECT fencing_token, expires_at FROM leases "
                            "WHERE project_id = ? AND lease_id = ?",
                            (scoped_project, fenced_row["lease_id"]),
                        ).fetchone()
                    else:
                        resource_type = "attempt" if table == "attempts" else "job"
                        lease_row = connection.execute(
                            "SELECT fencing_token, expires_at FROM leases "
                            "WHERE project_id = ? AND resource_type = ? AND resource_id = ? "
                            "ORDER BY fencing_token DESC LIMIT 1",
                            (scoped_project, resource_type, row_id),
                        ).fetchone()
                if (
                    lease_row is None
                    or int(lease_row["fencing_token"]) != fencing_token
                    or lease_row["expires_at"] <= _timestamp(lease_check_at)
                ):
                    raise DomainError(
                        ErrorCode.LEASE_LOST,
                        "Lease is missing, expired, or fenced by a newer owner",
                        retryable=True,
                        details={
                            "table": table,
                            "row_id": row_id,
                            "fencing_token": fencing_token,
                        },
                    )
            cursor = connection.execute(sql, parameters)
            if cursor.rowcount != 1:
                raise DomainError(
                    error_code,
                    "The row version or fencing token is stale",
                    retryable=error_code is ErrorCode.CONFLICT,
                    details={
                        "table": table,
                        "row_id": row_id,
                        "expected_version": expected_version,
                        "fencing_token": fencing_token,
                    },
                )
            row = connection.execute(
                f"SELECT version FROM {table} WHERE {key} = ?", (row_id,)
            ).fetchone()
            if row is None:
                raise DomainError(ErrorCode.NOT_FOUND, "Updated row disappeared")
            return int(row["version"])

    def execute_idempotent(
        self,
        project_id: str,
        command_name: str,
        idempotency_key: str,
        payload: Any,
        operation: Callable[[sqlite3.Connection], Any],
        *,
        expires_at: datetime | None = None,
    ) -> IdempotencyResult:
        """Execute a command once and replay its original JSON result thereafter."""

        payload_hash = _payload_hash(payload)
        with self.transaction(immediate=True) as connection:
            existing = connection.execute(
                """
                SELECT payload_hash, result_json
                FROM idempotency_records
                WHERE project_id = ? AND command_name = ? AND idempotency_key = ?
                """,
                (project_id, command_name, idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["payload_hash"] != payload_hash:
                    raise DomainError(
                        ErrorCode.CONFLICT,
                        "Idempotency key was already used with a different payload",
                        details={
                            "project_id": project_id,
                            "command_name": command_name,
                            "idempotency_key": idempotency_key,
                        },
                    )
                return IdempotencyResult(json.loads(existing["result_json"]), replayed=True)

            result = operation(connection)
            result_json = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            connection.execute(
                """
                INSERT INTO idempotency_records(
                    project_id, command_name, idempotency_key, payload_hash,
                    result_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    command_name,
                    idempotency_key,
                    payload_hash,
                    result_json,
                    _timestamp(),
                    _timestamp(expires_at) if expires_at else None,
                ),
            )
            return IdempotencyResult(result, replayed=False)

    def acquire_lease(
        self,
        project_id: str,
        resource_type: str,
        resource_id: str,
        owner_id: str,
        *,
        ttl: timedelta = timedelta(minutes=5),
        lease_id: str | None = None,
        now: datetime | None = None,
    ) -> Lease:
        """Create, renew, or take over a lease while incrementing its fencing token."""

        if ttl.total_seconds() <= 0:
            raise ValueError("Lease TTL must be positive")
        current = now or _utc_now()
        now_text = _timestamp(current)
        expires_text = _timestamp(current + ttl)
        with self.transaction(immediate=True) as connection:
            row = connection.execute(
                """
                SELECT lease_id, owner_id, fencing_token, expires_at, version
                FROM leases
                WHERE project_id = ? AND resource_type = ? AND resource_id = ?
                """,
                (project_id, resource_type, resource_id),
            ).fetchone()
            if row is None:
                token = 1
                actual_lease_id = lease_id or f"lease_{project_id}_{resource_type}_{resource_id}"
                connection.execute(
                    """
                    INSERT INTO leases(
                        lease_id, project_id, resource_type, resource_id, owner_id,
                        fencing_token, expires_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        actual_lease_id,
                        project_id,
                        resource_type,
                        resource_id,
                        owner_id,
                        token,
                        expires_text,
                        now_text,
                    ),
                )
            else:
                token = int(row["fencing_token"])
                actual_lease_id = str(row["lease_id"])
                if row["expires_at"] > now_text and row["owner_id"] != owner_id:
                    raise DomainError(
                        ErrorCode.CONFLICT,
                        "Resource lease is held by another owner",
                        retryable=True,
                        details={"resource_type": resource_type, "resource_id": resource_id},
                    )
                if row["expires_at"] <= now_text:
                    token += 1
                connection.execute(
                    """
                    UPDATE leases
                    SET owner_id = ?, fencing_token = ?, expires_at = ?, version = version + 1
                    WHERE lease_id = ? AND version = ?
                    """,
                    (owner_id, token, expires_text, actual_lease_id, int(row["version"])),
                )
            return Lease(
                actual_lease_id,
                project_id,
                resource_type,
                resource_id,
                owner_id,
                token,
                expires_text,
            )

    def assert_lease(
        self,
        project_id: str,
        resource_type: str,
        resource_id: str,
        lease_id: str,
        owner_id: str,
        fencing_token: int,
        *,
        now: datetime | None = None,
    ) -> None:
        """Reject missing, expired, or superseded lease credentials."""

        row = self._connection.execute(
            """
            SELECT owner_id, fencing_token, expires_at
            FROM leases
            WHERE project_id = ? AND resource_type = ? AND resource_id = ? AND lease_id = ?
            """,
            (project_id, resource_type, resource_id, lease_id),
        ).fetchone()
        if (
            row is None
            or row["owner_id"] != owner_id
            or int(row["fencing_token"]) != fencing_token
            or row["expires_at"] <= _timestamp(now)
        ):
            raise DomainError(
                ErrorCode.LEASE_LOST,
                "Lease is missing, expired, or fenced by a newer owner",
                retryable=True,
                details={"resource_type": resource_type, "resource_id": resource_id},
            )
