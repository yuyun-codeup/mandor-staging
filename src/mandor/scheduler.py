"""Durable scheduler and dispatch recovery primitives.

The scheduler only persists intent while holding the SQLite transaction. Provider
calls are made by :class:`Dispatcher` after the transaction commits. Ambiguous
launches are represented explicitly and reconciled by idempotency key; they are
never retried blindly.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import uuid4

from mandor.domain.errors import DomainError, ErrorCode
from mandor.domain.states import AttemptState
from mandor.domain.transitions import transition
from mandor.storage.sqlite import Lease, SQLiteStore


def _timestamp(value: datetime | None = None) -> str:
    current = value or datetime.now(UTC)
    return current.astimezone(UTC).isoformat().replace("+00:00", "Z")


class LaunchAmbiguous(Exception):
    """The dispatcher cannot prove whether the launch was accepted."""


class LaunchRejected(Exception):
    """The dispatcher rejected the launch before accepting work."""


class LaunchStatus(StrEnum):
    UNKNOWN = "unknown"
    DISPATCHED = "dispatched"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class LaunchReceipt:
    """Provider-independent result of a dispatch call."""

    external_handle: str


@dataclass(frozen=True)
class ExternalObservation:
    """Provider-independent status returned during reconciliation."""

    external_handle: str
    status: LaunchStatus


class Dispatcher(Protocol):
    """Minimal dispatch/reconciliation adapter used by the scheduler."""

    def launch(self, *, idempotency_key: str, attempt_id: str, runner_id: str) -> LaunchReceipt:
        ...

    def observe(self, *, idempotency_key: str) -> ExternalObservation | None:
        ...


class ArtifactVerifier(Protocol):
    """Minimal artifact reader used by recovery checks."""

    def get_bytes(self, artifact: str) -> bytes:
        ...


class ScmHeadReader(Protocol):
    """Minimal SCM head reader used by recovery checks."""

    def current_head(self, repository: str, ref: str) -> str:
        ...


class FakeDispatcher:
    """Deterministic dispatcher for failure-injection and restart tests.

    ``launch`` is idempotent by key. ``fail_after_accept`` stores the launch and
    then raises :class:`LaunchAmbiguous`, modelling a process crash after a
    provider accepted an idempotent request.
    """

    def __init__(self) -> None:
        self.launches: dict[str, ExternalObservation] = {}
        self.fail_before_accept = False
        self.fail_after_accept = False
        self.next_status = LaunchStatus.DISPATCHED

    def launch(self, *, idempotency_key: str, attempt_id: str, runner_id: str) -> LaunchReceipt:
        del runner_id
        existing = self.launches.get(idempotency_key)
        if existing is not None:
            return LaunchReceipt(existing.external_handle)
        if self.fail_before_accept:
            raise DomainError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "fake dispatcher was unavailable before acceptance",
                retryable=True,
            )
        handle = f"fake:{attempt_id}"
        observation = ExternalObservation(handle, self.next_status)
        self.launches[idempotency_key] = observation
        if self.fail_after_accept:
            raise LaunchAmbiguous("fake process crashed after provider acceptance")
        return LaunchReceipt(handle)

    def observe(self, *, idempotency_key: str) -> ExternalObservation | None:
        return self.launches.get(idempotency_key)

    def set_status(self, idempotency_key: str, status: LaunchStatus) -> None:
        current = self.launches[idempotency_key]
        self.launches[idempotency_key] = ExternalObservation(current.external_handle, status)


@dataclass(frozen=True)
class ScheduledAttempt:
    project_id: str
    attempt_id: str
    job_id: str
    lease: Lease
    state: AttemptState
    version: int


class FailureDisposition(StrEnum):
    RETRY = "retry"
    RECONCILE = "reconcile"
    DEAD_LETTER = "dead_letter"


def classify_failure(error: BaseException) -> FailureDisposition:
    """Map a dispatch failure to a safe action, never retrying ambiguity."""

    if isinstance(error, LaunchAmbiguous):
        return FailureDisposition.RECONCILE
    if isinstance(error, DomainError):
        if error.code is ErrorCode.AMBIGUOUS_REQUEST:
            return FailureDisposition.RECONCILE
        if error.code in {
            ErrorCode.CONFLICT,
            ErrorCode.LEASE_LOST,
            ErrorCode.PROVIDER_UNAVAILABLE,
            ErrorCode.PROVIDER_RATE_LIMITED,
        }:
            return FailureDisposition.RETRY
    if isinstance(error, LaunchRejected):
        return FailureDisposition.DEAD_LETTER
    return FailureDisposition.DEAD_LETTER


class Scheduler:
    """Coordinates durable dispatch intent and post-commit provider calls."""

    def __init__(
        self,
        store: SQLiteStore,
        *,
        owner_id: str,
        lease_ttl: timedelta = timedelta(minutes=5),
        artifact_store: ArtifactVerifier | None = None,
        scm: ScmHeadReader | None = None,
    ) -> None:
        self.store = store
        self.owner_id = owner_id
        self.lease_ttl = lease_ttl
        self.artifact_store = artifact_store
        self.scm = scm

    def schedule_attempt(
        self,
        *,
        project_id: str,
        run_id: str,
        step_id: str,
        runner_id: str,
        actor_id: str,
        idempotency_key: str,
        attempt_id: str | None = None,
        scheduled_at: datetime | None = None,
        now: datetime | None = None,
        run_version: int | None = None,
        step_version: int | None = None,
        prepare_graph: Callable[[sqlite3.Connection], None] | None = None,
        job_kind: str = "dispatch",
    ) -> ScheduledAttempt:
        """Create an attempt, lease, dispatch job, and outbox intent atomically."""

        if job_kind not in {"dispatch", "owner_review"}:
            raise ValueError("Unsupported dispatch kind")
        current = now or datetime.now(UTC)
        attempt_id = attempt_id or f"attempt:{uuid4().hex}"
        job_id = f"dispatch:{attempt_id}"
        lease_id = f"lease:attempt:{attempt_id}"
        lease_expires = current + self.lease_ttl
        now_text = _timestamp(current)
        scheduled_text = _timestamp(scheduled_at or current)
        with self.store.transaction(immediate=True) as connection:
            if prepare_graph is not None:
                # The owner graph and canonical scheduled attempt must appear together or not at all.
                prepare_graph(connection)
            existing = connection.execute(
                """
                SELECT * FROM attempts
                WHERE project_id = ? AND idempotency_key = ?
                """,
                (project_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["run_id"] != run_id
                    or existing["step_id"] != step_id
                    or existing["runner_id"] != runner_id
                    or existing["actor_id"] != actor_id
                ):
                    raise DomainError(ErrorCode.CONFLICT, "Idempotency key targets another attempt")
                job = connection.execute(
                    "SELECT scheduled_at, kind FROM jobs WHERE project_id = ? AND job_id = ?",
                    (project_id, f"dispatch:{existing['attempt_id']}"),
                ).fetchone()
                if job is None or job["kind"] != job_kind or (scheduled_at is not None and job["scheduled_at"] != scheduled_text):
                    raise DomainError(ErrorCode.CONFLICT, "Idempotency key has a different dispatch schedule")
                lease = self._read_lease(connection, project_id, existing["lease_id"])
                if lease is None:
                    raise DomainError(ErrorCode.LEASE_LOST, "Scheduled attempt lease is missing")
                return ScheduledAttempt(
                    project_id,
                    existing["attempt_id"],
                    f"dispatch:{existing['attempt_id']}",
                    lease,
                    AttemptState(existing["state"]),
                    int(existing["version"]),
                )

            run = connection.execute(
                "SELECT project_id, state, version FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            step = connection.execute(
                "SELECT project_id, run_id, state, version FROM steps WHERE step_id = ?", (step_id,)
            ).fetchone()
            if run is None or step is None or run["project_id"] != project_id or step["project_id"] != project_id:
                raise DomainError(ErrorCode.NOT_FOUND, "Run or step does not belong to project")
            if step["run_id"] != run_id:
                raise DomainError(ErrorCode.CONFLICT, "Step does not belong to run")
            if run_version is not None and int(run["version"]) != run_version:
                raise DomainError(ErrorCode.CONFLICT, "Run version is stale", retryable=True)
            if step_version is not None and int(step["version"]) != step_version:
                raise DomainError(ErrorCode.CONFLICT, "Step version is stale", retryable=True)
            if run["state"] in {"succeeded", "failed", "cancelled"} or step["state"] in {
                "succeeded",
                "failed",
                "cancelled",
            }:
                raise DomainError(ErrorCode.CONFLICT, "Cannot schedule a terminal run or step")

            active = connection.execute(
                """
                SELECT attempt_id, state
                FROM attempts
                WHERE project_id = ? AND step_id = ?
                  AND state IN ('pending', 'dispatching', 'dispatched', 'running', 'unknown', 'reconciling')
                ORDER BY attempt_id
                LIMIT 1
                """,
                (project_id, step_id),
            ).fetchone()
            if active is not None:
                raise DomainError(
                    ErrorCode.CONFLICT,
                    "Step already has an active attempt",
                    retryable=True,
                    details={
                        "step_id": step_id,
                        "attempt_id": active["attempt_id"],
                        "state": active["state"],
                    },
                )

            lease = self._acquire_lease(connection, project_id, attempt_id, lease_id, current, lease_expires)
            connection.execute(
                """
                INSERT INTO attempts(
                    attempt_id, project_id, run_id, step_id, runner_id, actor_id,
                    idempotency_key, state, lease_id, fencing_token
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    project_id,
                    run_id,
                    step_id,
                    runner_id,
                    actor_id,
                    idempotency_key,
                    AttemptState.PENDING.value,
                    lease.lease_id,
                    lease.fencing_token,
                ),
            )
            connection.execute(
                """
                INSERT INTO jobs(job_id, project_id, kind, state, scheduled_at, lease_id, fencing_token)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    project_id,
                    job_kind,
                    "pending",
                    scheduled_text,
                    lease.lease_id,
                    lease.fencing_token,
                ),
            )
            payload = {
                "attempt_id": attempt_id,
                "job_id": job_id,
                "runner_id": runner_id,
                "idempotency_key": idempotency_key,
            }
            connection.execute(
                """
                INSERT INTO outbox_events(
                    event_id, project_id, event_type, payload_json, created_at, available_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    f"outbox:{job_id}",
                    project_id,
                    "attempt.dispatch.queued",
                    json.dumps(payload, sort_keys=True),
                    now_text,
                    scheduled_text,
                ),
            )
            connection.execute(
                """
                INSERT INTO audit_records(audit_id, project_id, action, actor_id, occurred_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    f"audit:{job_id}",
                    project_id,
                    "attempt.scheduled",
                    actor_id,
                    now_text,
                    json.dumps(payload, sort_keys=True),
                ),
            )
            return ScheduledAttempt(project_id, attempt_id, job_id, lease, AttemptState.PENDING, 1)

    def dispatch_attempt(
        self,
        attempt_id: str,
        dispatcher: Dispatcher,
        *,
        now: datetime | None = None,
        before_write: Callable[[sqlite3.Connection], None] | None = None,
    ) -> AttemptState:
        """Dispatch once, with the external call strictly outside DB transactions."""

        row = self.store.fetch_one("attempts", attempt_id)
        if row is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Attempt does not exist")
        state = AttemptState(row["state"])
        if state in {
            AttemptState.DISPATCHED,
            AttemptState.RUNNING,
            AttemptState.SUCCEEDED,
            AttemptState.FAILED,
            AttemptState.TIMED_OUT,
            AttemptState.CANCELLED,
        }:
            return state
        if state is AttemptState.RECONCILING or state is AttemptState.UNKNOWN:
            return self.reconcile_attempt(attempt_id, dispatcher, now=now, before_write=before_write)
        if state is AttemptState.DISPATCHING:
            if row["external_handle"]:
                return state
            self._set_attempt_state(row, AttemptState.UNKNOWN, before_write=before_write)
            return AttemptState.UNKNOWN
        if state is not AttemptState.PENDING:
            raise DomainError(ErrorCode.INVALID_TRANSITION, f"Cannot dispatch from {state.value}")

        # Use the verified PENDING row. A racing version change must fail CAS,
        # never silently become a no-op that still invokes launch.
        self._set_attempt_state(row, AttemptState.DISPATCHING, before_write=before_write)
        try:
            receipt = dispatcher.launch(
                idempotency_key=row["idempotency_key"],
                attempt_id=attempt_id,
                runner_id=row["runner_id"],
            )
        except BaseException as error:
            disposition = classify_failure(error)
            latest = self.store.fetch_one("attempts", attempt_id)
            if latest is None:
                raise
            if disposition is FailureDisposition.RECONCILE:
                self._set_attempt_state(latest, AttemptState.UNKNOWN, before_write=before_write)
                return AttemptState.UNKNOWN
            if disposition is FailureDisposition.RETRY:
                self._set_attempt_state(latest, AttemptState.PENDING, before_write=before_write)
                return AttemptState.PENDING
            self._set_attempt_state(latest, AttemptState.FAILED, before_write=before_write)
            self._dead_letter(latest, str(error))
            return AttemptState.FAILED

        latest = self.store.fetch_one("attempts", attempt_id)
        if latest is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Attempt disappeared during dispatch")
        self._set_attempt_state(
            latest, AttemptState.DISPATCHED, external_handle=receipt.external_handle, before_write=before_write,
        )
        if before_write is None:
            self._set_job_state(f"dispatch:{attempt_id}", "dispatched")
        return AttemptState.DISPATCHED

    def reconcile_attempt(
        self,
        attempt_id: str,
        dispatcher: Dispatcher,
        *,
        now: datetime | None = None,
        before_write: Callable[[sqlite3.Connection], None] | None = None,
    ) -> AttemptState:
        """Reconcile an UNKNOWN launch by idempotency key without launching again."""

        row = self.store.fetch_one("attempts", attempt_id)
        if row is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Attempt does not exist")
        state = AttemptState(row["state"])
        if state is AttemptState.DISPATCHING and not row["external_handle"]:
            self._set_attempt_state(row, AttemptState.UNKNOWN, before_write=before_write)
            row = self.store.fetch_one("attempts", attempt_id)
            assert row is not None
            state = AttemptState.UNKNOWN
        if state is AttemptState.UNKNOWN:
            self._set_attempt_state(row, AttemptState.RECONCILING, before_write=before_write)
            row = self.store.fetch_one("attempts", attempt_id)
            assert row is not None
        elif state is not AttemptState.RECONCILING:
            return state
        observation = dispatcher.observe(idempotency_key=row["idempotency_key"])
        if observation is None:
            return AttemptState.RECONCILING
        target = {
            LaunchStatus.DISPATCHED: AttemptState.DISPATCHED,
            LaunchStatus.RUNNING: AttemptState.RUNNING,
            LaunchStatus.SUCCEEDED: AttemptState.SUCCEEDED,
            LaunchStatus.FAILED: AttemptState.FAILED,
            LaunchStatus.TIMED_OUT: AttemptState.TIMED_OUT,
            LaunchStatus.CANCELLED: AttemptState.CANCELLED,
            LaunchStatus.UNKNOWN: AttemptState.RECONCILING,
        }[observation.status]
        if target is AttemptState.RECONCILING:
            return target
        latest = self.store.fetch_one("attempts", attempt_id)
        assert latest is not None
        self._set_attempt_state(
            latest, target, external_handle=observation.external_handle, before_write=before_write,
        )
        if before_write is None and target in {
            AttemptState.DISPATCHED,
            AttemptState.RUNNING,
            AttemptState.SUCCEEDED,
            AttemptState.FAILED,
            AttemptState.TIMED_OUT,
            AttemptState.CANCELLED,
        }:
            self._set_job_state(f"dispatch:{attempt_id}", target.value)
        return target

    def apply_callback(
        self,
        attempt_id: str,
        *,
        external_handle: str,
        status: LaunchStatus,
        fencing_token: int | None = None,
    ) -> AttemptState:
        """Apply a callback once and reject stale or out-of-order terminal updates."""

        row = self.store.fetch_one("attempts", attempt_id)
        if row is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Attempt does not exist")
        if row["external_handle"] not in {None, external_handle}:
            raise DomainError(ErrorCode.CONFLICT, "Callback handle does not match attempt")
        target = {
            LaunchStatus.DISPATCHED: AttemptState.DISPATCHED,
            LaunchStatus.RUNNING: AttemptState.RUNNING,
            LaunchStatus.SUCCEEDED: AttemptState.SUCCEEDED,
            LaunchStatus.FAILED: AttemptState.FAILED,
            LaunchStatus.TIMED_OUT: AttemptState.TIMED_OUT,
            LaunchStatus.CANCELLED: AttemptState.CANCELLED,
            LaunchStatus.UNKNOWN: AttemptState.UNKNOWN,
        }[status]
        current = AttemptState(row["state"])
        if current is target:
            return current
        if current in {
            AttemptState.SUCCEEDED,
            AttemptState.FAILED,
            AttemptState.TIMED_OUT,
            AttemptState.CANCELLED,
        }:
            raise DomainError(ErrorCode.INVALID_TRANSITION, "Out-of-order terminal callback")
        updates = {"state": target.value, "external_handle": external_handle}
        token = int(row["fencing_token"] if fencing_token is None else fencing_token)
        if token != int(row["fencing_token"]):
            raise DomainError(ErrorCode.LEASE_LOST, "Callback fencing token is stale", retryable=True)
        transition(current, target)
        self.store.fenced_compare_and_set(
            "attempts",
            attempt_id,
            int(row["version"]),
            token,
            updates,
            project_id=row["project_id"],
        )
        return target

    def recovery_scan(self, *, project_id: str, now: datetime | None = None) -> list[str]:
        """Return jobs needing recovery and mark dispatch-without-handle UNKNOWN."""

        now_text = _timestamp(now)
        rows = self.store._connection.execute(
            """
            SELECT job_id FROM jobs
            WHERE project_id = ? AND state IN ('pending', 'retry', 'unknown') AND scheduled_at <= ?
            ORDER BY scheduled_at, job_id
            """,
            (project_id, now_text),
        ).fetchall()
        job_ids = [str(row["job_id"]) for row in rows]
        attempts = self.store._connection.execute(
            """
            SELECT * FROM attempts
            WHERE project_id = ? AND state = 'dispatching' AND external_handle IS NULL
            """,
            (project_id,),
        ).fetchall()
        for row in attempts:
            try:
                self._set_attempt_state(row, AttemptState.UNKNOWN)
            except DomainError as error:
                if error.code is not ErrorCode.LEASE_LOST:
                    raise
                recovery_id = self._record_recovery(
                    project_id=project_id,
                    resource_type="attempt",
                    resource_id=row["attempt_id"],
                    reason=error.code.value,
                    payload={"attempt_id": row["attempt_id"]},
                )
                if recovery_id not in job_ids:
                    job_ids.append(recovery_id)
            job_id = f"dispatch:{row['attempt_id']}"
            if job_id not in job_ids:
                job_ids.append(job_id)
        ambiguous = self.store._connection.execute(
            """
            SELECT attempt_id FROM attempts
            WHERE project_id = ? AND state IN ('unknown', 'reconciling')
            """,
            (project_id,),
        ).fetchall()
        for row in ambiguous:
            job_id = f"dispatch:{row['attempt_id']}"
            if job_id not in job_ids:
                job_ids.append(job_id)
        undelivered = self.store._connection.execute(
            """
            SELECT event_id FROM outbox_events
            WHERE project_id = ? AND published_at IS NULL AND available_at <= ?
            """,
            (project_id, now_text),
        ).fetchall()
        job_ids.extend(
            event_id for event_id in (f"outbox:{row['event_id']}" for row in undelivered)
            if event_id not in job_ids
        )
        expired = self.store._connection.execute(
            """
            SELECT DISTINCT a.attempt_id
            FROM attempts a JOIN leases l ON l.lease_id = a.lease_id
            WHERE a.project_id = ? AND l.expires_at <= ?
              AND a.state NOT IN ('succeeded', 'failed', 'timed_out', 'cancelled')
            """,
            (project_id, now_text),
        ).fetchall()
        for row in expired:
            job_id = f"dispatch:{row['attempt_id']}"
            if job_id not in job_ids:
                job_ids.append(job_id)
        job_ids.extend(self._scan_artifact_recovery(project_id))
        job_ids.extend(self._scan_target_recovery(project_id))
        return job_ids

    def _scan_artifact_recovery(self, project_id: str) -> list[str]:
        if self.artifact_store is None:
            return []
        rows = self.store._connection.execute(
            "SELECT artifact_id, digest FROM artifacts WHERE project_id = ? ORDER BY artifact_id",
            (project_id,),
        ).fetchall()
        recovery_ids: list[str] = []
        for row in rows:
            try:
                self.artifact_store.get_bytes(row["digest"])
            except DomainError as error:
                recovery_id = self._record_recovery(
                    project_id=project_id,
                    resource_type="artifact",
                    resource_id=row["artifact_id"],
                    reason=error.code.value,
                    payload={"digest": row["digest"], "error_code": error.code.value},
                )
                recovery_ids.append(recovery_id)
                self._mark_project_publish_recovery(project_id)
        return recovery_ids

    def _scan_target_recovery(self, project_id: str) -> list[str]:
        if self.scm is None:
            return []
        rows = self.store._connection.execute(
            """
            SELECT * FROM publish_operations
            WHERE project_id = ? AND state IN ('queued', 'running', 'reconciling')
            ORDER BY publish_operation_id
            """,
            (project_id,),
        ).fetchall()
        recovery_ids: list[str] = []
        for row in rows:
            expected = row["observed_target_head"]
            if not expected:
                continue
            try:
                observed = self.scm.current_head(row["target_repository_role"], row["target_ref"])
            except DomainError as error:
                observed = None
                reason = error.code.value
            else:
                reason = "target_drift" if observed != expected else None
            if reason is None:
                continue
            recovery_id = self._record_recovery(
                project_id=project_id,
                resource_type="publish_operation",
                resource_id=row["publish_operation_id"],
                reason=reason,
                payload={
                    "expected_target_head": expected,
                    "observed_target_head": observed,
                    "target_ref": row["target_ref"],
                },
            )
            recovery_ids.append(recovery_id)
            self._set_publish_reconciling(row)
        return recovery_ids

    def _mark_project_publish_recovery(self, project_id: str) -> None:
        rows = self.store._connection.execute(
            """
            SELECT * FROM publish_operations
            WHERE project_id = ? AND state IN ('queued', 'running')
            ORDER BY publish_operation_id
            """,
            (project_id,),
        ).fetchall()
        for row in rows:
            self._set_publish_reconciling(row)

    def _set_publish_reconciling(self, row: sqlite3.Row) -> None:
        self.store.compare_and_set(
            "publish_operations",
            row["publish_operation_id"],
            int(row["version"]),
            {"state": "reconciling"},
            project_id=row["project_id"],
        )

    def _record_recovery(
        self,
        *,
        project_id: str,
        resource_type: str,
        resource_id: str,
        reason: str,
        payload: dict[str, object],
    ) -> str:
        recovery_id = f"recovery:{resource_type}:{resource_id}"
        now_text = _timestamp()
        with self.store.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO recovery_records(
                    recovery_id, project_id, resource_type, resource_id,
                    state, reason, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    recovery_id,
                    project_id,
                    resource_type,
                    resource_id,
                    "blocked",
                    reason,
                    json.dumps(payload, sort_keys=True),
                    now_text,
                    now_text,
                ),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO audit_records(
                    audit_id, project_id, action, actor_id, occurred_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    f"audit:{recovery_id}",
                    project_id,
                    "recovery.blocked",
                    "system",
                    now_text,
                    json.dumps(
                        {
                            "recovery_id": recovery_id,
                            "resource_type": resource_type,
                            "resource_id": resource_id,
                            "reason": reason,
                            **payload,
                        },
                        sort_keys=True,
                    ),
                ),
            )
        return recovery_id

    def _set_attempt_state(
        self, row: sqlite3.Row, target: AttemptState, *,
        before_write: Callable[[sqlite3.Connection], None] | None = None, **updates: str,
    ) -> int:
        current = AttemptState(row["state"])
        if current is target:
            return int(row["version"])
        transition(current, target)
        fields = {"state": target.value, **updates}
        return self.store.fenced_compare_and_set(
            "attempts",
            row["attempt_id"],
            int(row["version"]),
            int(row["fencing_token"]),
            fields,
            project_id=row["project_id"],
            before_write=before_write,
        )

    def _set_job_state(self, job_id: str, state: str) -> None:
        row = self.store.fetch_one("jobs", job_id)
        if row is None or row["state"] == state:
            return
        self.store.compare_and_set("jobs", job_id, int(row["version"]), {"state": state}, project_id=row["project_id"])

    def _dead_letter(self, row: sqlite3.Row, reason: str) -> None:
        self.store._connection.execute(
            """
            INSERT OR IGNORE INTO dead_letters(dead_letter_id, project_id, job_id, reason, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                f"dead:{row['attempt_id']}:{row['version']}",
                row["project_id"],
                f"dispatch:{row['attempt_id']}",
                reason,
                json.dumps({"attempt_id": row["attempt_id"]}, sort_keys=True),
                _timestamp(),
            ),
        )

    @staticmethod
    def _read_lease(connection: sqlite3.Connection, project_id: str, lease_id: str | None) -> Lease | None:
        if not lease_id:
            return None
        row = connection.execute(
            "SELECT * FROM leases WHERE project_id = ? AND lease_id = ?", (project_id, lease_id)
        ).fetchone()
        if row is None:
            return None
        return Lease(
            row["lease_id"],
            row["project_id"],
            row["resource_type"],
            row["resource_id"],
            row["owner_id"],
            int(row["fencing_token"]),
            row["expires_at"],
        )

    def _acquire_lease(
        self,
        connection: sqlite3.Connection,
        project_id: str,
        resource_id: str,
        lease_id: str,
        current: datetime,
        expires: datetime,
    ) -> Lease:
        now_text = _timestamp(current)
        expires_text = _timestamp(expires)
        row = connection.execute(
            """
            SELECT * FROM leases
            WHERE project_id = ? AND resource_type = 'attempt' AND resource_id = ?
            """,
            (project_id, resource_id),
        ).fetchone()
        if row is None:
            token = 1
            connection.execute(
                """
                INSERT INTO leases(
                    lease_id, project_id, resource_type, resource_id, owner_id,
                    fencing_token, expires_at, created_at
                ) VALUES (?, ?, 'attempt', ?, ?, ?, ?, ?)
                """,
                (lease_id, project_id, resource_id, self.owner_id, token, expires_text, now_text),
            )
        else:
            if row["expires_at"] > now_text and row["owner_id"] != self.owner_id:
                raise DomainError(ErrorCode.CONFLICT, "Resource lease is held by another owner", retryable=True)
            token = int(row["fencing_token"]) + (1 if row["expires_at"] <= now_text else 0)
            lease_id = str(row["lease_id"])
            connection.execute(
                """
                UPDATE leases SET owner_id = ?, fencing_token = ?, expires_at = ?, version = version + 1
                WHERE lease_id = ? AND version = ?
                """,
                (self.owner_id, token, expires_text, lease_id, int(row["version"])),
            )
        return Lease(lease_id, project_id, "attempt", resource_id, self.owner_id, token, expires_text)
