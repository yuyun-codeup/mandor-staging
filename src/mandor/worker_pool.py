"""Durable local worker-pool watch and dependency-aware assignment.

The pool is deliberately provider-neutral.  It stores worker leases, whole-issue
assignments, dependency checks, outcomes, and bounded audit records in SQLite.
It never calls a provider, starts a daemon, or treats synthetic output as
staging or production evidence.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Self

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,79}$")
_REASON_PATTERN = re.compile(r"^[a-z0-9_.:-]{1,80}$")
_SECRET_PATTERN = re.compile(r"(?i)(secret|token|password|credential|api[_-]?key)")
_MAX_TTL_SECONDS = 24 * 60 * 60
_MAX_ITEMS = 64


def _now(value: datetime | None = None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("timestamps must include a UTC offset")
    return current.astimezone(UTC)


def _stamp(value: datetime | None = None) -> str:
    return _now(value).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_stamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError("invalid timestamp")
    normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("timestamps must include a UTC offset")
    return parsed.astimezone(UTC)


def _validate_id(value: str, label: str) -> str:
    if not isinstance(value, str) or _ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{label} must be an opaque bounded identifier")
    return value


def _validate_reason(value: str | None) -> str | None:
    if value is None:
        return None
    if _REASON_PATTERN.fullmatch(value) is None:
        raise ValueError("reason must be a bounded machine-readable code")
    return value


def _validate_ttl(ttl: timedelta) -> float:
    seconds = ttl.total_seconds()
    if seconds <= 0 or seconds > _MAX_TTL_SECONDS:
        raise ValueError("lease TTL must be between 0 and 86400 seconds")
    return seconds


def _redact_text(value: str, *, limit: int = 160) -> str:
    bounded = value[:limit]
    if _SECRET_PATTERN.search(bounded):
        return "[redacted]"
    return bounded.replace("\x00", "")


def _json_list(values: Iterable[str], label: str) -> str:
    normalized = sorted({_validate_id(value, label) for value in values})
    if len(normalized) > _MAX_ITEMS:
        raise ValueError(f"{label} list is too large")
    return json.dumps(normalized, separators=(",", ":"))


def _decode_list(value: str) -> tuple[str, ...]:
    decoded = json.loads(value)
    if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
        raise ValueError("stored list is malformed")
    return tuple(decoded)


class PoolErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    LEASE_LOST = "lease_lost"
    PROJECT_SCOPE_MISMATCH = "project_scope_mismatch"
    CAPABILITY_MISMATCH = "capability_mismatch"
    DEPENDENCY_BLOCKED = "dependency_blocked"
    UNKNOWN_REQUIRES_RECONCILIATION = "unknown_requires_reconciliation"
    RETRY_EXHAUSTED = "retry_exhausted"


class WorkerPoolError(Exception):
    """Stable, safe error returned by worker-pool commands."""

    def __init__(
        self,
        code: PoolErrorCode,
        message: str,
        *,
        details: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class WorkerStatus(StrEnum):
    IDLE = "idle"
    WORKING = "working"
    BLOCKED = "blocked"
    FINISHED = "finished"
    EXPIRED = "expired"


class TaskStatus(StrEnum):
    READY = "ready"
    CLAIMED = "claimed"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"
    HOLD = "hold"


class TaskOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class WorkerLease:
    project_id: str
    worker_id: str
    role: str
    capabilities: tuple[str, ...]
    lease_id: str
    lease_epoch: int
    expires_at: str
    status: WorkerStatus


@dataclass(frozen=True, slots=True)
class Assignment:
    project_id: str
    task_id: str
    title: str
    worker_id: str
    lease_id: str
    lease_epoch: int
    attempt: int
    expires_at: str
    status: TaskStatus = TaskStatus.CLAIMED

    def safe_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "task_id": self.task_id,
            "title": _redact_text(self.title),
            "worker_id": self.worker_id,
            "lease_epoch": self.lease_epoch,
            "attempt": self.attempt,
            "expires_at": self.expires_at,
            "status": self.status.value,
        }


@dataclass(frozen=True, slots=True)
class Completion:
    task_id: str
    status: TaskStatus
    attempts: int
    reason: str | None
    next_assignment: Assignment | None = None

    def safe_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status.value,
            "attempts": self.attempts,
            "reason": self.reason,
            "next_assignment": (
                self.next_assignment.safe_dict() if self.next_assignment is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class _Candidate:
    row: sqlite3.Row
    reason: str | None
    missing_dependencies: tuple[str, ...]
    missing_capabilities: tuple[str, ...]


class WorkerPool:
    """Durable SQLite worker registry and whole-issue assignment queue."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._connection.row_factory = sqlite3.Row

    @classmethod
    def open(cls, database: str = ":memory:") -> Self:
        connection = sqlite3.connect(
            str(database),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA journal_mode = WAL")
        pool = cls(connection)
        pool._migrate()
        return pool

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    @contextmanager
    def _transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        if self._connection.in_transaction:
            raise RuntimeError("nested worker-pool transactions are not supported")
        self._connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield self._connection
        except BaseException:
            if self._connection.in_transaction:
                self._connection.rollback()
            raise
        else:
            self._connection.commit()

    def _migrate(self) -> None:
        with self._transaction(immediate=True) as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS worker_pool_workers (
                    worker_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    heartbeat_at TEXT NOT NULL,
                    lease_id TEXT NOT NULL,
                    lease_epoch INTEGER NOT NULL CHECK (lease_epoch > 0),
                    lease_expires_at TEXT NOT NULL,
                    lease_ttl_seconds REAL NOT NULL CHECK (lease_ttl_seconds > 0),
                    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
                    last_reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS worker_pool_tasks (
                    task_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    required_capabilities_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                    max_attempts INTEGER NOT NULL CHECK (max_attempts BETWEEN 1 AND 32),
                    available_at TEXT NOT NULL,
                    claimed_by TEXT,
                    lease_id TEXT,
                    lease_epoch INTEGER,
                    lease_expires_at TEXT,
                    last_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_worker_pool_tasks_ready
                    ON worker_pool_tasks(project_id, status, available_at, priority, created_at);
                CREATE INDEX IF NOT EXISTS idx_worker_pool_workers_project
                    ON worker_pool_workers(project_id, status, worker_id);

                CREATE TABLE IF NOT EXISTS worker_pool_audit (
                    event_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    worker_id TEXT,
                    task_id TEXT,
                    reason TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_worker_pool_audit_project
                    ON worker_pool_audit(project_id, occurred_at DESC);
                """
            )

    def _audit(
        self,
        connection: sqlite3.Connection,
        *,
        project_id: str,
        action: str,
        actor_id: str,
        reason: str,
        worker_id: str | None = None,
        task_id: str | None = None,
        payload: dict[str, Any] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO worker_pool_audit(
                event_id, project_id, action, actor_id, worker_id, task_id,
                reason, occurred_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"audit_{uuid.uuid4().hex}",
                _validate_id(project_id, "project_id"),
                _validate_id(action, "action"),
                _validate_id(actor_id, "actor_id"),
                _validate_id(worker_id, "worker_id") if worker_id else None,
                _validate_id(task_id, "task_id") if task_id else None,
                _validate_reason(reason) or "unspecified",
                _stamp(occurred_at),
                json.dumps(payload or {}, sort_keys=True, separators=(",", ":")),
            ),
        )

    def register_worker(
        self,
        project_id: str,
        role: str,
        capabilities: Iterable[str],
        *,
        worker_id: str | None = None,
        lease_ttl: timedelta = timedelta(minutes=5),
        now: datetime | None = None,
    ) -> WorkerLease:
        project_id = _validate_id(project_id, "project_id")
        role = _validate_id(role, "role")
        ttl_seconds = _validate_ttl(lease_ttl)
        current = _now(now)
        worker_id = _validate_id(worker_id or f"worker_{uuid.uuid4().hex[:20]}", "worker_id")
        capabilities_json = _json_list(capabilities, "capability")
        capability_tuple = tuple(json.loads(capabilities_json))
        lease_id = f"lease_{worker_id}_1"
        expires = current + timedelta(seconds=ttl_seconds)
        with self._transaction(immediate=True) as connection:
            existing = connection.execute(
                "SELECT worker_id FROM worker_pool_workers WHERE worker_id = ?", (worker_id,)
            ).fetchone()
            if existing is not None:
                raise WorkerPoolError(
                    PoolErrorCode.CONFLICT,
                    "worker_id is already registered",
                    details={"worker_id": worker_id},
                )
            connection.execute(
                """
                INSERT INTO worker_pool_workers(
                    worker_id, project_id, role, capabilities_json, status,
                    heartbeat_at, lease_id, lease_epoch, lease_expires_at,
                    lease_ttl_seconds, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    worker_id,
                    project_id,
                    role,
                    capabilities_json,
                    WorkerStatus.IDLE.value,
                    _stamp(current),
                    lease_id,
                    _stamp(expires),
                    ttl_seconds,
                    _stamp(current),
                ),
            )
            self._audit(
                connection,
                project_id=project_id,
                action="worker_registered",
                actor_id=worker_id,
                worker_id=worker_id,
                reason="registered",
                occurred_at=current,
            )
        return WorkerLease(
            project_id,
            worker_id,
            role,
            capability_tuple,
            lease_id,
            1,
            _stamp(expires),
            WorkerStatus.IDLE,
        )

    def resume_worker(
        self,
        worker_id: str,
        *,
        now: datetime | None = None,
        lease_ttl: timedelta | None = None,
    ) -> WorkerLease:
        worker_id = _validate_id(worker_id, "worker_id")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT * FROM worker_pool_workers WHERE worker_id = ?", (worker_id,)
            ).fetchone()
            if row is None:
                raise WorkerPoolError(PoolErrorCode.NOT_FOUND, "worker is not registered")
            if _parse_stamp(row["lease_expires_at"]) > current and row["status"] != WorkerStatus.EXPIRED:
                raise WorkerPoolError(
                    PoolErrorCode.CONFLICT,
                    "worker lease is still active",
                    details={"worker_id": worker_id},
                )
            ttl_seconds = (
                _validate_ttl(lease_ttl)
                if lease_ttl is not None
                else float(row["lease_ttl_seconds"])
            )
            epoch = int(row["lease_epoch"]) + 1
            lease_id = f"lease_{worker_id}_{epoch}"
            expires = current + timedelta(seconds=ttl_seconds)
            connection.execute(
                """
                UPDATE worker_pool_workers
                SET status = ?, heartbeat_at = ?, lease_id = ?, lease_epoch = ?,
                    lease_expires_at = ?, lease_ttl_seconds = ?, version = version + 1,
                    last_reason = NULL
                WHERE worker_id = ? AND lease_epoch = ?
                """,
                (
                    WorkerStatus.IDLE.value,
                    _stamp(current),
                    lease_id,
                    epoch,
                    _stamp(expires),
                    ttl_seconds,
                    worker_id,
                    int(row["lease_epoch"]),
                ),
            )
            self._audit(
                connection,
                project_id=row["project_id"],
                action="worker_resumed",
                actor_id=worker_id,
                worker_id=worker_id,
                reason="lease_recovered",
                occurred_at=current,
            )
            return WorkerLease(
                row["project_id"],
                worker_id,
                row["role"],
                tuple(json.loads(row["capabilities_json"])),
                lease_id,
                epoch,
                _stamp(expires),
                WorkerStatus.IDLE,
            )

    def heartbeat(
        self,
        worker_id: str,
        lease_id: str,
        *,
        now: datetime | None = None,
        status: WorkerStatus | None = None,
    ) -> WorkerLease:
        worker_id = _validate_id(worker_id, "worker_id")
        lease_id = _validate_id(lease_id, "lease_id")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT * FROM worker_pool_workers WHERE worker_id = ?", (worker_id,)
            ).fetchone()
            if row is None:
                raise WorkerPoolError(PoolErrorCode.NOT_FOUND, "worker is not registered")
            if row["lease_id"] != lease_id or _parse_stamp(row["lease_expires_at"]) <= current:
                self._audit(
                    connection,
                    project_id=row["project_id"],
                    action="worker_heartbeat_rejected",
                    actor_id=worker_id,
                    worker_id=worker_id,
                    reason="lease_lost",
                    occurred_at=current,
                )
                connection.commit()
                raise WorkerPoolError(PoolErrorCode.LEASE_LOST, "worker heartbeat lease is stale")
            if row["status"] == WorkerStatus.FINISHED.value:
                raise WorkerPoolError(PoolErrorCode.CONFLICT, "finished worker cannot heartbeat")
            next_status = status.value if status is not None else row["status"]
            if next_status not in {
                WorkerStatus.IDLE.value,
                WorkerStatus.WORKING.value,
                WorkerStatus.BLOCKED.value,
            }:
                raise ValueError("heartbeat status must be idle, working, or blocked")
            expires = current + timedelta(seconds=float(row["lease_ttl_seconds"]))
            connection.execute(
                """
                UPDATE worker_pool_workers
                SET status = ?, heartbeat_at = ?, lease_expires_at = ?,
                    version = version + 1, last_reason = NULL
                WHERE worker_id = ? AND lease_id = ? AND lease_epoch = ?
                """,
                (
                    next_status,
                    _stamp(current),
                    _stamp(expires),
                    worker_id,
                    lease_id,
                    int(row["lease_epoch"]),
                ),
            )
            return WorkerLease(
                row["project_id"],
                worker_id,
                row["role"],
                tuple(json.loads(row["capabilities_json"])),
                lease_id,
                int(row["lease_epoch"]),
                _stamp(expires),
                WorkerStatus(next_status),
            )

    def finish_worker(self, worker_id: str, lease_id: str, *, now: datetime | None = None) -> None:
        worker_id = _validate_id(worker_id, "worker_id")
        lease_id = _validate_id(lease_id, "lease_id")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            row = self._require_worker(connection, worker_id, lease_id, current)
            assigned = connection.execute(
                """
                SELECT COUNT(*) AS count FROM worker_pool_tasks
                WHERE claimed_by = ? AND status IN ('claimed', 'running')
                """,
                (worker_id,),
            ).fetchone()["count"]
            if assigned:
                raise WorkerPoolError(
                    PoolErrorCode.CONFLICT,
                    "worker cannot finish with an assigned issue",
                    details={"assigned_count": str(assigned)},
                )
            connection.execute(
                """
                UPDATE worker_pool_workers
                SET status = ?, version = version + 1, last_reason = ?
                WHERE worker_id = ? AND lease_id = ?
                """,
                (WorkerStatus.FINISHED.value, "finished", worker_id, lease_id),
            )
            self._audit(
                connection,
                project_id=row["project_id"],
                action="worker_finished",
                actor_id=worker_id,
                worker_id=worker_id,
                reason="finished",
                occurred_at=current,
            )

    def create_task(
        self,
        project_id: str,
        task_id: str,
        title: str,
        *,
        dependencies: Iterable[str] = (),
        required_capabilities: Iterable[str] = (),
        priority: int = 0,
        max_attempts: int = 3,
        available_at: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        project_id = _validate_id(project_id, "project_id")
        task_id = _validate_id(task_id, "task_id")
        if not isinstance(title, str) or not title.strip() or len(title) > 400:
            raise ValueError("task title must be non-empty and bounded")
        if type(priority) is not int or not -1000 <= priority <= 1000:
            raise ValueError("priority must be between -1000 and 1000")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 32:
            raise ValueError("max_attempts must be between 1 and 32")
        dependencies_json = _json_list(dependencies, "dependency")
        capabilities_json = _json_list(required_capabilities, "capability")
        current = _now(now)
        ready_at = _now(available_at or current)
        with self._transaction(immediate=True) as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO worker_pool_tasks(
                        task_id, project_id, title, priority, dependencies_json,
                        required_capabilities_json, status, attempts, max_attempts,
                        available_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        project_id,
                        title,
                        priority,
                        dependencies_json,
                        capabilities_json,
                        TaskStatus.READY.value,
                        max_attempts,
                        _stamp(ready_at),
                        _stamp(current),
                        _stamp(current),
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise WorkerPoolError(
                    PoolErrorCode.CONFLICT,
                    "task_id is already registered",
                    details={"task_id": task_id},
                ) from error
            self._audit(
                connection,
                project_id=project_id,
                action="task_created",
                actor_id="coordinator",
                task_id=task_id,
                reason="created",
                occurred_at=current,
            )

    def _require_worker(
        self,
        connection: sqlite3.Connection,
        worker_id: str,
        lease_id: str,
        current: datetime,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM worker_pool_workers WHERE worker_id = ?", (worker_id,)
        ).fetchone()
        if row is None:
            raise WorkerPoolError(PoolErrorCode.NOT_FOUND, "worker is not registered")
        if row["lease_id"] != lease_id or _parse_stamp(row["lease_expires_at"]) <= current:
            raise WorkerPoolError(PoolErrorCode.LEASE_LOST, "worker lease is stale")
        if row["status"] == WorkerStatus.FINISHED.value:
            raise WorkerPoolError(PoolErrorCode.CONFLICT, "finished worker cannot claim work")
        return row

    def _candidate(
        self,
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        capabilities: set[str],
    ) -> _Candidate:
        dependencies = _decode_list(row["dependencies_json"])
        missing_dependencies: list[str] = []
        for dependency in dependencies:
            dep = connection.execute(
                """
                SELECT status FROM worker_pool_tasks
                WHERE project_id = ? AND task_id = ?
                """,
                (row["project_id"], dependency),
            ).fetchone()
            if dep is None or dep["status"] != TaskStatus.SUCCEEDED.value:
                missing_dependencies.append(dependency)
        required = set(_decode_list(row["required_capabilities_json"]))
        missing_capabilities = tuple(sorted(required - capabilities))
        if missing_dependencies:
            return _Candidate(
                row,
                "dependency_blocked",
                tuple(missing_dependencies),
                missing_capabilities,
            )
        if missing_capabilities:
            return _Candidate(row, "capability_mismatch", (), missing_capabilities)
        return _Candidate(row, None, (), ())

    def _assignment_from_row(self, row: sqlite3.Row) -> Assignment:
        return Assignment(
            project_id=row["project_id"],
            task_id=row["task_id"],
            title=row["title"],
            worker_id=row["claimed_by"],
            lease_id=row["lease_id"],
            lease_epoch=int(row["lease_epoch"]),
            attempt=int(row["attempts"]),
            expires_at=row["lease_expires_at"],
            status=TaskStatus(row["status"]),
        )

    def _claim_next_locked(
        self,
        connection: sqlite3.Connection,
        worker: sqlite3.Row,
        current: datetime,
    ) -> Assignment | None:
        if worker["status"] != WorkerStatus.IDLE.value:
            return None
        capabilities = set(_decode_list(worker["capabilities_json"]))
        candidates = connection.execute(
            """
            SELECT * FROM worker_pool_tasks
            WHERE project_id = ? AND status = ? AND available_at <= ?
              AND attempts < max_attempts
            ORDER BY priority DESC, created_at ASC, task_id ASC
            LIMIT 64
            """,
            (worker["project_id"], TaskStatus.READY.value, _stamp(current)),
        ).fetchall()
        for row in candidates:
            candidate = self._candidate(connection, row, capabilities)
            if candidate.reason is not None:
                continue
            epoch = int(worker["lease_epoch"])
            connection.execute(
                """
                UPDATE worker_pool_tasks
                SET status = ?, attempts = attempts + 1, claimed_by = ?,
                    lease_id = ?, lease_epoch = ?, lease_expires_at = ?,
                    last_reason = NULL, updated_at = ?
                WHERE task_id = ? AND project_id = ? AND status = ?
                """,
                (
                    TaskStatus.CLAIMED.value,
                    worker["worker_id"],
                    worker["lease_id"],
                    epoch,
                    worker["lease_expires_at"],
                    _stamp(current),
                    row["task_id"],
                    worker["project_id"],
                    TaskStatus.READY.value,
                ),
            )
            if connection.execute("SELECT changes()").fetchone()[0] != 1:
                continue
            connection.execute(
                """
                UPDATE worker_pool_workers
                SET status = ?, version = version + 1, last_reason = NULL
                WHERE worker_id = ? AND lease_id = ? AND lease_epoch = ?
                """,
                (
                    WorkerStatus.WORKING.value,
                    worker["worker_id"],
                    worker["lease_id"],
                    epoch,
                ),
            )
            claimed = connection.execute(
                "SELECT * FROM worker_pool_tasks WHERE task_id = ?", (row["task_id"],)
            ).fetchone()
            assert claimed is not None
            self._audit(
                connection,
                project_id=worker["project_id"],
                action="task_claimed",
                actor_id=worker["worker_id"],
                worker_id=worker["worker_id"],
                task_id=row["task_id"],
                reason="dependency_ready",
                payload={"attempt": int(claimed["attempts"]), "priority": int(row["priority"])},
                occurred_at=current,
            )
            return self._assignment_from_row(claimed)
        return None

    def claim_next(
        self,
        worker_id: str,
        lease_id: str,
        *,
        now: datetime | None = None,
    ) -> Assignment | None:
        worker_id = _validate_id(worker_id, "worker_id")
        lease_id = _validate_id(lease_id, "lease_id")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            worker = self._require_worker(connection, worker_id, lease_id, current)
            return self._claim_next_locked(connection, worker, current)

    def claim_task(
        self,
        worker_id: str,
        lease_id: str,
        task_id: str,
        *,
        now: datetime | None = None,
    ) -> Assignment:
        worker_id = _validate_id(worker_id, "worker_id")
        lease_id = _validate_id(lease_id, "lease_id")
        task_id = _validate_id(task_id, "task_id")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            worker = self._require_worker(connection, worker_id, lease_id, current)
            row = connection.execute(
                "SELECT * FROM worker_pool_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise WorkerPoolError(PoolErrorCode.NOT_FOUND, "task is not registered")
            if row["project_id"] != worker["project_id"]:
                self._audit(
                    connection,
                    project_id=worker["project_id"],
                    action="claim_rejected",
                    actor_id=worker_id,
                    worker_id=worker_id,
                    task_id=task_id,
                    reason="project_scope_mismatch",
                    occurred_at=current,
                )
                connection.commit()
                raise WorkerPoolError(
                    PoolErrorCode.PROJECT_SCOPE_MISMATCH,
                    "worker and task belong to different projects",
                )
            if worker["status"] != WorkerStatus.IDLE.value:
                raise WorkerPoolError(PoolErrorCode.CONFLICT, "worker is not idle")
            if row["status"] != TaskStatus.READY.value:
                raise WorkerPoolError(PoolErrorCode.CONFLICT, "task is not ready")
            candidate = self._candidate(connection, row, set(_decode_list(worker["capabilities_json"])))
            if candidate.reason == "dependency_blocked":
                self._audit(
                    connection,
                    project_id=worker["project_id"],
                    action="claim_rejected",
                    actor_id=worker_id,
                    worker_id=worker_id,
                    task_id=task_id,
                    reason="dependency_blocked",
                    payload={"missing_dependencies": list(candidate.missing_dependencies)},
                    occurred_at=current,
                )
                connection.commit()
                raise WorkerPoolError(
                    PoolErrorCode.DEPENDENCY_BLOCKED,
                    "task dependencies are not complete",
                )
            if candidate.reason == "capability_mismatch":
                self._audit(
                    connection,
                    project_id=worker["project_id"],
                    action="claim_rejected",
                    actor_id=worker_id,
                    worker_id=worker_id,
                    task_id=task_id,
                    reason="capability_mismatch",
                    payload={"missing_capabilities": list(candidate.missing_capabilities)},
                    occurred_at=current,
                )
                connection.commit()
                raise WorkerPoolError(
                    PoolErrorCode.CAPABILITY_MISMATCH,
                    "worker lacks required task capability",
                )
            return self._claim_next_specific_locked(connection, worker, row, current)

    def _claim_next_specific_locked(
        self,
        connection: sqlite3.Connection,
        worker: sqlite3.Row,
        row: sqlite3.Row,
        current: datetime,
    ) -> Assignment:
        connection.execute(
            """
            UPDATE worker_pool_tasks
            SET status = ?, attempts = attempts + 1, claimed_by = ?,
                lease_id = ?, lease_epoch = ?, lease_expires_at = ?,
                updated_at = ?
            WHERE task_id = ? AND project_id = ? AND status = ?
            """,
            (
                TaskStatus.CLAIMED.value,
                worker["worker_id"],
                worker["lease_id"],
                int(worker["lease_epoch"]),
                worker["lease_expires_at"],
                _stamp(current),
                row["task_id"],
                worker["project_id"],
                TaskStatus.READY.value,
            ),
        )
        if connection.execute("SELECT changes()").fetchone()[0] != 1:
            raise WorkerPoolError(PoolErrorCode.CONFLICT, "task was claimed by another worker")
        connection.execute(
            """
            UPDATE worker_pool_workers
            SET status = ?, version = version + 1, last_reason = NULL
            WHERE worker_id = ? AND lease_id = ?
            """,
            (WorkerStatus.WORKING.value, worker["worker_id"], worker["lease_id"]),
        )
        claimed = connection.execute(
            "SELECT * FROM worker_pool_tasks WHERE task_id = ?", (row["task_id"],)
        ).fetchone()
        assert claimed is not None
        self._audit(
            connection,
            project_id=worker["project_id"],
            action="task_claimed",
            actor_id=worker["worker_id"],
            worker_id=worker["worker_id"],
            task_id=row["task_id"],
            reason="explicit_ready_claim",
            occurred_at=current,
        )
        return self._assignment_from_row(claimed)

    def start_task(
        self,
        worker_id: str,
        lease_id: str,
        task_id: str,
        *,
        now: datetime | None = None,
    ) -> Assignment:
        worker_id = _validate_id(worker_id, "worker_id")
        lease_id = _validate_id(lease_id, "lease_id")
        task_id = _validate_id(task_id, "task_id")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            worker = self._require_worker(connection, worker_id, lease_id, current)
            row = self._require_task_claim(connection, worker, task_id, current)
            if row["status"] == TaskStatus.CLAIMED.value:
                connection.execute(
                    """
                    UPDATE worker_pool_tasks
                    SET status = ?, updated_at = ?
                    WHERE task_id = ? AND status = ?
                    """,
                    (
                        TaskStatus.RUNNING.value,
                        _stamp(current),
                        task_id,
                        TaskStatus.CLAIMED.value,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM worker_pool_tasks WHERE task_id = ?", (task_id,)
                ).fetchone()
                assert row is not None
                self._audit(
                    connection,
                    project_id=worker["project_id"],
                    action="task_started",
                    actor_id=worker_id,
                    worker_id=worker_id,
                    task_id=task_id,
                    reason="started",
                    occurred_at=current,
                )
            return self._assignment_from_row(row)

    def _require_task_claim(
        self,
        connection: sqlite3.Connection,
        worker: sqlite3.Row,
        task_id: str,
        current: datetime,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM worker_pool_tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise WorkerPoolError(PoolErrorCode.NOT_FOUND, "task is not registered")
        if row["project_id"] != worker["project_id"]:
            raise WorkerPoolError(PoolErrorCode.PROJECT_SCOPE_MISMATCH, "task belongs to another project")
        if (
            row["claimed_by"] != worker["worker_id"]
            or row["lease_id"] != worker["lease_id"]
            or int(row["lease_epoch"]) != int(worker["lease_epoch"])
            or row["status"] not in {TaskStatus.CLAIMED.value, TaskStatus.RUNNING.value}
            or _parse_stamp(row["lease_expires_at"]) <= current
        ):
            raise WorkerPoolError(PoolErrorCode.LEASE_LOST, "task claim is stale or missing")
        return row

    def complete(
        self,
        worker_id: str,
        lease_id: str,
        task_id: str,
        outcome: TaskOutcome | str,
        *,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> Completion:
        worker_id = _validate_id(worker_id, "worker_id")
        lease_id = _validate_id(lease_id, "lease_id")
        task_id = _validate_id(task_id, "task_id")
        try:
            normalized = TaskOutcome(outcome)
        except ValueError as error:
            raise ValueError("outcome must be succeeded, failed, unknown, or blocked") from error
        reason = _validate_reason(reason)
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            worker = self._require_worker(connection, worker_id, lease_id, current)
            row = self._require_task_claim(connection, worker, task_id, current)
            attempts = int(row["attempts"])
            next_assignment: Assignment | None = None
            if normalized is TaskOutcome.SUCCEEDED:
                new_status = TaskStatus.SUCCEEDED
                next_reason = reason or "completed"
            elif normalized is TaskOutcome.UNKNOWN:
                new_status = TaskStatus.UNKNOWN
                next_reason = reason or "unknown_requires_reconciliation"
            elif normalized is TaskOutcome.BLOCKED:
                new_status = TaskStatus.BLOCKED
                next_reason = reason or "permanent_blocker"
            elif attempts < int(row["max_attempts"]):
                new_status = TaskStatus.READY
                next_reason = reason or "retryable_failure"
            else:
                new_status = TaskStatus.BLOCKED
                next_reason = "retry_exhausted"
            connection.execute(
                """
                UPDATE worker_pool_tasks
                SET status = ?, claimed_by = NULL, lease_id = NULL, lease_epoch = NULL,
                    lease_expires_at = NULL, last_reason = ?, updated_at = ?
                WHERE task_id = ? AND claimed_by = ? AND lease_id = ?
                """,
                (
                    new_status.value,
                    next_reason,
                    _stamp(current),
                    task_id,
                    worker_id,
                    lease_id,
                ),
            )
            connection.execute(
                """
                UPDATE worker_pool_workers
                SET status = ?, version = version + 1, last_reason = ?
                WHERE worker_id = ? AND lease_id = ?
                """,
                (
                    WorkerStatus.IDLE.value,
                    next_reason,
                    worker_id,
                    lease_id,
                ),
            )
            self._audit(
                connection,
                project_id=worker["project_id"],
                action="task_completed",
                actor_id=worker_id,
                worker_id=worker_id,
                task_id=task_id,
                reason=next_reason,
                payload={"status": new_status.value, "attempts": attempts},
                occurred_at=current,
            )
            if normalized is TaskOutcome.SUCCEEDED:
                refreshed = connection.execute(
                    "SELECT * FROM worker_pool_workers WHERE worker_id = ?", (worker_id,)
                ).fetchone()
                assert refreshed is not None
                next_assignment = self._claim_next_locked(connection, refreshed, current)
            return Completion(task_id, new_status, attempts, next_reason, next_assignment)

    def requeue(
        self,
        worker_id: str,
        lease_id: str,
        task_id: str,
        *,
        reason: str = "worker_requeue",
        now: datetime | None = None,
    ) -> Completion:
        reason = _validate_reason(reason) or "worker_requeue"
        return self.complete(
            worker_id,
            lease_id,
            task_id,
            TaskOutcome.FAILED,
            reason=reason,
            now=now,
        )

    def reconcile_unknown(
        self,
        task_id: str,
        outcome: TaskOutcome | str,
        *,
        actor_id: str = "coordinator",
        reason: str | None = None,
        now: datetime | None = None,
    ) -> Completion:
        task_id = _validate_id(task_id, "task_id")
        actor_id = _validate_id(actor_id, "actor_id")
        try:
            normalized = TaskOutcome(outcome)
        except ValueError as error:
            raise ValueError("unknown reconciliation outcome is invalid") from error
        if normalized is TaskOutcome.UNKNOWN:
            raise WorkerPoolError(
                PoolErrorCode.UNKNOWN_REQUIRES_RECONCILIATION,
                "unknown outcome must be reconciled to a trusted terminal state",
            )
        if normalized not in {TaskOutcome.SUCCEEDED, TaskOutcome.FAILED, TaskOutcome.BLOCKED}:
            raise ValueError("unknown can only reconcile to succeeded, failed, or blocked")
        reason = _validate_reason(reason)
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT * FROM worker_pool_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise WorkerPoolError(PoolErrorCode.NOT_FOUND, "task is not registered")
            if row["status"] != TaskStatus.UNKNOWN.value:
                raise WorkerPoolError(
                    PoolErrorCode.CONFLICT,
                    "only unknown tasks can be reconciled",
                )
            attempts = int(row["attempts"])
            if normalized is TaskOutcome.SUCCEEDED:
                status = TaskStatus.SUCCEEDED
                next_reason = reason or "reconciled_succeeded"
            elif normalized is TaskOutcome.BLOCKED:
                status = TaskStatus.BLOCKED
                next_reason = reason or "reconciled_blocker"
            elif attempts < int(row["max_attempts"]):
                status = TaskStatus.READY
                next_reason = reason or "reconciled_retry"
            else:
                status = TaskStatus.BLOCKED
                next_reason = "retry_exhausted"
            connection.execute(
                """
                UPDATE worker_pool_tasks
                SET status = ?, last_reason = ?, updated_at = ?
                WHERE task_id = ? AND status = ?
                """,
                (
                    status.value,
                    next_reason,
                    _stamp(current),
                    task_id,
                    TaskStatus.UNKNOWN.value,
                ),
            )
            self._audit(
                connection,
                project_id=row["project_id"],
                action="task_reconciled",
                actor_id=actor_id,
                task_id=task_id,
                reason=next_reason,
                payload={"status": status.value, "attempts": attempts},
                occurred_at=current,
            )
            return Completion(task_id, status, attempts, next_reason)

    def _expire_locked(
        self,
        connection: sqlite3.Connection,
        current: datetime,
    ) -> int:
        expired_tasks = connection.execute(
            """
            SELECT * FROM worker_pool_tasks
            WHERE status IN ('claimed', 'running')
              AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
            ORDER BY project_id, task_id
            """,
            (_stamp(current),),
        ).fetchall()
        count = 0
        for row in expired_tasks:
            attempts = int(row["attempts"])
            status = (
                TaskStatus.READY
                if attempts < int(row["max_attempts"])
                else TaskStatus.BLOCKED
            )
            reason = "lease_expired" if status is TaskStatus.READY else "retry_exhausted"
            connection.execute(
                """
                UPDATE worker_pool_tasks
                SET status = ?, claimed_by = NULL, lease_id = NULL, lease_epoch = NULL,
                    lease_expires_at = NULL, last_reason = ?, updated_at = ?
                WHERE task_id = ? AND status IN ('claimed', 'running')
                """,
                (status.value, reason, _stamp(current), row["task_id"]),
            )
            if connection.execute("SELECT changes()").fetchone()[0] == 1:
                count += 1
                self._audit(
                    connection,
                    project_id=row["project_id"],
                    action="task_lease_expired",
                    actor_id="coordinator",
                    worker_id=row["claimed_by"],
                    task_id=row["task_id"],
                    reason=reason,
                    occurred_at=current,
                )
        expired_workers = connection.execute(
            """
            SELECT * FROM worker_pool_workers
            WHERE status NOT IN ('finished', 'expired')
              AND lease_expires_at <= ?
            ORDER BY project_id, worker_id
            """,
            (_stamp(current),),
        ).fetchall()
        for row in expired_workers:
            connection.execute(
                """
                UPDATE worker_pool_workers
                SET status = ?, version = version + 1, last_reason = ?
                WHERE worker_id = ? AND status NOT IN ('finished', 'expired')
                """,
                (WorkerStatus.EXPIRED.value, "heartbeat_expired", row["worker_id"]),
            )
            self._audit(
                connection,
                project_id=row["project_id"],
                action="worker_lease_expired",
                actor_id="coordinator",
                worker_id=row["worker_id"],
                reason="heartbeat_expired",
                occurred_at=current,
            )
        return count + len(expired_workers)

    def expire_leases(self, *, now: datetime | None = None) -> int:
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            return self._expire_locked(connection, current)

    def watch(
        self,
        project_id: str,
        *,
        now: datetime | None = None,
        max_assignments: int = 5,
    ) -> dict[str, Any]:
        project_id = _validate_id(project_id, "project_id")
        if type(max_assignments) is not int or not 0 <= max_assignments <= _MAX_ITEMS:
            raise ValueError("max_assignments must be between 0 and 64")
        current = _now(now)
        with self._transaction(immediate=True) as connection:
            self._expire_locked(connection, current)
            workers = connection.execute(
                """
                SELECT * FROM worker_pool_workers
                WHERE project_id = ? AND status = ?
                  AND lease_expires_at > ?
                ORDER BY worker_id
                LIMIT ?
                """,
                (project_id, WorkerStatus.IDLE.value, _stamp(current), max_assignments),
            ).fetchall()
            for worker in workers:
                self._claim_next_locked(connection, worker, current)
            return self._report_locked(connection, project_id, current)

    def report(
        self,
        project_id: str,
        *,
        now: datetime | None = None,
        max_workers: int = 64,
        max_candidates: int = 32,
        max_audit: int = 32,
    ) -> dict[str, Any]:
        project_id = _validate_id(project_id, "project_id")
        limits = (max_workers, max_candidates, max_audit)
        if any(type(limit) is not int or not 0 <= limit <= _MAX_ITEMS for limit in limits):
            raise ValueError("report limits must be between 0 and 64")
        current = _now(now)
        with self._transaction() as connection:
            return self._report_locked(
                connection,
                project_id,
                current,
                max_workers=max_workers,
                max_candidates=max_candidates,
                max_audit=max_audit,
            )

    def _report_locked(
        self,
        connection: sqlite3.Connection,
        project_id: str,
        current: datetime,
        *,
        max_workers: int = 64,
        max_candidates: int = 32,
        max_audit: int = 32,
    ) -> dict[str, Any]:
        workers = connection.execute(
            """
            SELECT * FROM worker_pool_workers
            WHERE project_id = ?
            ORDER BY worker_id
            LIMIT ?
            """,
            (project_id, max_workers),
        ).fetchall()
        worker_output: list[dict[str, Any]] = []
        for row in workers:
            assigned_row = connection.execute(
                """
                SELECT * FROM worker_pool_tasks
                WHERE project_id = ? AND claimed_by = ?
                  AND status IN ('claimed', 'running')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (project_id, row["worker_id"]),
            ).fetchone()
            worker_output.append(
                {
                    "worker_id": row["worker_id"],
                    "role": row["role"],
                    "capabilities": list(_decode_list(row["capabilities_json"])),
                    "status": row["status"],
                    "heartbeat_at": row["heartbeat_at"],
                    "lease_expires_at": row["lease_expires_at"],
                    "heartbeat_stale": _parse_stamp(row["lease_expires_at"]) <= current,
                    "assigned": (
                        {
                            "task_id": assigned_row["task_id"],
                            "title": _redact_text(assigned_row["title"]),
                            "status": assigned_row["status"],
                            "attempt": assigned_row["attempts"],
                        }
                        if assigned_row is not None
                        else None
                    ),
                }
            )
        counts = {
            status.value: int(
                connection.execute(
                    "SELECT COUNT(*) FROM worker_pool_tasks WHERE project_id = ? AND status = ?",
                    (project_id, status.value),
                ).fetchone()[0]
            )
            for status in TaskStatus
        }
        candidate_rows = connection.execute(
            """
            SELECT * FROM worker_pool_tasks
            WHERE project_id = ? AND status = ?
            ORDER BY priority DESC, created_at, task_id
            LIMIT ?
            """,
            (project_id, TaskStatus.READY.value, max_candidates),
        ).fetchall()
        candidates = []
        all_capabilities = set()
        for row in workers:
            all_capabilities.update(_decode_list(row["capabilities_json"]))
        for row in candidate_rows:
            candidate = self._candidate(connection, row, all_capabilities)
            candidates.append(
                {
                    "task_id": row["task_id"],
                    "title": _redact_text(row["title"]),
                    "priority": row["priority"],
                    "dependencies_ready": candidate.reason != "dependency_blocked",
                    "missing_dependencies": list(candidate.missing_dependencies),
                    "required_capabilities": list(_decode_list(row["required_capabilities_json"])),
                    "missing_capabilities": list(candidate.missing_capabilities),
                    "reason": candidate.reason or "ready",
                }
            )
        audit_rows = connection.execute(
            """
            SELECT event_id, action, actor_id, worker_id, task_id, reason, occurred_at
            FROM worker_pool_audit
            WHERE project_id = ?
            ORDER BY occurred_at DESC, event_id DESC
            LIMIT ?
            """,
            (project_id, max_audit),
        ).fetchall()
        return {
            "project_id": project_id,
            "workers": worker_output,
            "task_counts": counts,
            "ready_candidates": candidates,
            "audit": [dict(row) for row in audit_rows],
            "evidence_class": "automated-local",
            "not_staging_evidence": True,
            "provider_authorized": False,
            "release_authorized": False,
        }

    @staticmethod
    def seed_synthetic(
        pool: WorkerPool,
        *,
        project_id: str = "fixture-project",
        now: datetime | None = None,
    ) -> tuple[WorkerLease, ...]:
        project_id = _validate_id(project_id, "project_id")
        current = _now(now)
        workers = (
            ("worker-foundation", "foundation", ("contracts", "python")),
            ("worker-scheduler", "scheduler", ("scheduler", "python")),
            ("worker-adapter", "adapter", ("adapter", "python")),
            ("worker-security", "security", ("security", "python")),
            ("worker-docs", "documentation", ("docs",)),
            ("worker-qa", "qa-sentinel", ("qa", "python", "security")),
        )
        created: list[WorkerLease] = []
        for worker_id, role, capabilities in workers:
            try:
                created.append(
                    pool.register_worker(
                        project_id,
                        role,
                        capabilities,
                        worker_id=worker_id,
                        lease_ttl=timedelta(minutes=10),
                        now=current,
                    )
                )
            except WorkerPoolError as error:
                if error.code is not PoolErrorCode.CONFLICT:
                    raise
                with pool._transaction() as connection:
                    row = connection.execute(
                        "SELECT * FROM worker_pool_workers WHERE worker_id = ?", (worker_id,)
                    ).fetchone()
                if row is None or row["project_id"] != project_id:
                    raise
                created.append(
                    WorkerLease(
                        row["project_id"],
                        row["worker_id"],
                        row["role"],
                        tuple(_decode_list(row["capabilities_json"])),
                        row["lease_id"],
                        int(row["lease_epoch"]),
                        row["lease_expires_at"],
                        WorkerStatus(row["status"]),
                    )
                )
        tasks = (
            ("issue-foundation", "Foundation contracts", (), ("contracts",), 100),
            ("issue-scheduler", "Scheduler and recovery", ("issue-foundation",), ("scheduler",), 90),
            ("issue-adapter", "Adapters and artifacts", (), ("adapter",), 80),
            ("issue-security", "Security and reliability", (), ("security",), 70),
            ("issue-docs", "Operator documentation", (), ("docs",), 40),
            (
                "issue-qa",
                "QA sentinel milestone",
                ("issue-scheduler", "issue-adapter"),
                ("qa",),
                30,
            ),
        )
        for task_id, title, dependencies, capabilities, priority in tasks:
            try:
                pool.create_task(
                    project_id,
                    task_id,
                    title,
                    dependencies=dependencies,
                    required_capabilities=capabilities,
                    priority=priority,
                    now=current,
                )
            except WorkerPoolError as error:
                if error.code is not PoolErrorCode.CONFLICT:
                    raise
        return tuple(created)


def _demo_report(database: str, project_id: str) -> dict[str, Any]:
    current = datetime.now(UTC).replace(microsecond=0)
    with WorkerPool.open(database) as pool:
        WorkerPool.seed_synthetic(pool, project_id=project_id, now=current)
        return pool.watch(project_id, now=current, max_assignments=6)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mandor-worker-pool",
        description="Run a bounded local worker-pool watch fixture.",
    )
    parser.add_argument("--database", default=":memory:", help="SQLite path or :memory:")
    parser.add_argument("--project", default="fixture-project")
    parser.add_argument("--watch", action="store_true", help="assign ready whole issues once")
    parser.add_argument("--seed-five-workers", action="store_true", help="seed five workers plus QA")
    args = parser.parse_args(argv)
    if not args.seed_five_workers and not args.watch:
        args.seed_five_workers = True
    if args.seed_five_workers:
        output = _demo_report(args.database, args.project)
    else:
        with WorkerPool.open(args.database) as pool:
            output = pool.watch(args.project)
    print(json.dumps(output, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
