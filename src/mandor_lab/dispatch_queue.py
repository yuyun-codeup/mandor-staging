"""Bounded, fenced local dispatch claims over the scheduler's existing SQLite jobs."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.scheduler import (
    ExternalObservation,
    FakeDispatcher,
    LaunchReceipt,
    ScheduledAttempt,
    Scheduler,
)
from mandor_lab.storage.sqlite import SQLiteStore

_MAX_BATCH = 32
_RECONCILE = frozenset({AttemptState.DISPATCHING, AttemptState.UNKNOWN, AttemptState.RECONCILING})


def _time(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("dispatch queue times must include a UTC offset")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


class DispatchAction(StrEnum):
    DISPATCH = "dispatch"
    RECONCILE = "reconcile"
    ACKNOWLEDGE = "acknowledge"


def _action(attempt: AttemptState, job_state: str) -> DispatchAction:
    if attempt in _RECONCILE or job_state == "unknown":
        return DispatchAction.RECONCILE
    if attempt is AttemptState.PENDING:
        return DispatchAction.DISPATCH
    return DispatchAction.ACKNOWLEDGE


@dataclass(frozen=True)
class DispatchClaim:
    project_id: str
    job_id: str
    attempt_id: str
    owner_id: str
    lease_id: str
    fence: int
    action: DispatchAction


@dataclass(frozen=True)
class DispatchAck:
    job_id: str
    state: str
    replayed: bool


class _ProjectFakeDispatcher:
    """Match the scheduler's project-scoped idempotency at the fake boundary."""

    def __init__(self, project_id: str, dispatcher: FakeDispatcher) -> None:
        self.project_id = project_id
        self.dispatcher = dispatcher

    def _key(self, key: str) -> str:
        return f"{len(self.project_id)}:{self.project_id}:{key}"

    def launch(self, *, idempotency_key: str, attempt_id: str, runner_id: str) -> LaunchReceipt:
        return self.dispatcher.launch(
            idempotency_key=self._key(idempotency_key), attempt_id=attempt_id, runner_id=runner_id,
        )

    def observe(self, *, idempotency_key: str) -> ExternalObservation | None:
        return self.dispatcher.observe(idempotency_key=self._key(idempotency_key))


class SQLiteDispatchQueue:
    """Local/fake queue, bound to a trusted project and worker by the caller.

    A job lease arbitrates queue ownership; the scheduler remains responsible for
    attempt leases and transitions. No provider is reachable through this API.
    """

    def __init__(self, store: SQLiteStore, *, project_id: str, owner_id: str) -> None:
        if not project_id.strip() or not owner_id.strip():
            raise ValueError("project and owner are required")
        self.store = store
        self.project_id = project_id
        self.owner_id = owner_id
        self.scheduler = Scheduler(store, owner_id=owner_id)

    def enqueue(
        self, *, run_id: str, step_id: str, runner_id: str, actor_id: str,
        idempotency_key: str, now: datetime, scheduled_at: datetime | None = None,
        attempt_id: str | None = None,
    ) -> ScheduledAttempt:
        """Reuse the scheduler's transactional attempt/job/outbox and replay rules."""
        _time(now)
        if scheduled_at is not None:
            _time(scheduled_at)
        return self.scheduler.schedule_attempt(
            project_id=self.project_id, run_id=run_id, step_id=step_id, runner_id=runner_id,
            actor_id=actor_id, idempotency_key=idempotency_key, scheduled_at=scheduled_at,
            now=now, attempt_id=attempt_id,
        )

    def claim(self, *, limit: int, now: datetime, ttl: timedelta) -> tuple[DispatchClaim, ...]:
        """Claim due rows atomically in (scheduled_at, job_id) order; expired claims can be taken over."""
        if type(limit) is not int or not 1 <= limit <= _MAX_BATCH:
            raise ValueError("dispatch claim batch must contain 1 to 32 jobs")
        if ttl <= timedelta(0):
            raise ValueError("dispatch claim TTL must be positive")
        stamp, expires = _time(now), _time(now + ttl)
        with self.store.transaction(immediate=True) as connection:
            # Canonical UTC storage allows ISO strings both with and without fractional seconds.
            # Normalize the latter before comparisons so a fractional future tick is never due early.
            if not connection.execute(
                "SELECT 1 FROM projects WHERE project_id = ?", (self.project_id,),
            ).fetchone():
                raise DomainError(ErrorCode.NOT_FOUND, "Dispatch project unavailable")
            due = connection.execute(
                """
                SELECT * FROM (
                    SELECT j.job_id, j.state AS job_state, a.attempt_id, a.state AS attempt_state,
                           CASE WHEN length(j.scheduled_at) = 20
                                THEN substr(j.scheduled_at, 1, 19) || '.000000Z'
                                ELSE j.scheduled_at END AS due_at,
                           CASE WHEN length(l.expires_at) = 20
                                THEN substr(l.expires_at, 1, 19) || '.000000Z'
                                ELSE l.expires_at END AS claim_expires
                    FROM jobs j JOIN attempts a ON a.project_id = j.project_id
                        AND j.job_id = 'dispatch:' || a.attempt_id
                    LEFT JOIN leases l ON l.project_id = j.project_id
                        AND l.resource_type = 'job' AND l.resource_id = j.job_id
                    WHERE j.project_id = ? AND j.kind = 'dispatch'
                        AND j.state IN ('pending', 'retry', 'unknown')
                )
                WHERE due_at <= ? AND (claim_expires IS NULL OR claim_expires <= ?)
                ORDER BY due_at, job_id
                LIMIT ?
                """,
                (self.project_id, stamp, stamp, limit),
            ).fetchall()
            claims = []
            for row in due:
                lease = connection.execute(
                    """
                    INSERT INTO leases(lease_id, project_id, resource_type, resource_id,
                                       owner_id, fencing_token, expires_at, created_at)
                    VALUES (?, ?, 'job', ?, ?, 1, ?, ?)
                    ON CONFLICT(project_id, resource_type, resource_id) DO UPDATE SET
                        owner_id = excluded.owner_id, fencing_token = leases.fencing_token + 1,
                        expires_at = excluded.expires_at, version = leases.version + 1
                    RETURNING lease_id, fencing_token
                    """,
                    (f"lease:job:{row['job_id']}", self.project_id, row["job_id"],
                     self.owner_id, expires, stamp),
                ).fetchone()
                assert lease is not None
                connection.execute(
                    "UPDATE jobs SET lease_id = ?, fencing_token = ?, version = version + 1 "
                    "WHERE project_id = ? AND job_id = ?",
                    (lease["lease_id"], lease["fencing_token"], self.project_id, row["job_id"]),
                )
                claims.append(DispatchClaim(
                    self.project_id, row["job_id"], row["attempt_id"], self.owner_id,
                    lease["lease_id"], int(lease["fencing_token"]),
                    _action(AttemptState(row["attempt_state"]), row["job_state"]),
                ))
        return tuple(claims)

    def perform_fake(self, claim: DispatchClaim, dispatcher: FakeDispatcher) -> AttemptState:
        """Use the existing scheduler with its deterministic, non-network dispatcher."""
        if not isinstance(dispatcher, FakeDispatcher):
            raise TypeError("the local dispatch queue requires a fake dispatcher")
        with self.store.transaction(immediate=True) as connection:
            now = datetime.now(UTC)
            row = self._require(connection, claim, now)
            attempt = AttemptState(row["attempt_state"])
            action = _action(attempt, row["job_state"])
            if attempt is AttemptState.PENDING or attempt in _RECONCILE:
                self._recover_attempt_lease(connection, claim, now)
        def require_current_claim(connection: sqlite3.Connection) -> None:
            self._require(connection, claim, datetime.now(UTC))

        project_fake = _ProjectFakeDispatcher(self.project_id, dispatcher)
        if action is DispatchAction.RECONCILE:
            return self.scheduler.reconcile_attempt(
                claim.attempt_id, project_fake, before_write=require_current_claim,
            )
        if action is DispatchAction.DISPATCH:
            return self.scheduler.dispatch_attempt(
                claim.attempt_id, project_fake, before_write=require_current_claim,
            )
        return attempt

    def acknowledge(self, claim: DispatchClaim, *, idempotency_key: str, now: datetime) -> DispatchAck:
        """Record the scheduler outcome once; replay never bypasses an expired or replaced fence."""
        if not idempotency_key.strip():
            raise ValueError("dispatch acknowledgment key is required")
        with self.store.transaction() as connection:
            self._require(connection, claim, now)

        def apply(connection: sqlite3.Connection) -> dict[str, str]:
            row = self._require(connection, claim, now)
            attempt = AttemptState(row["attempt_state"])
            if attempt in _RECONCILE or (attempt is AttemptState.PENDING and row["job_state"] == "unknown"):
                state = "unknown"
            else:
                state = "retry" if attempt is AttemptState.PENDING else attempt.value
            connection.execute(
                "UPDATE jobs SET state = ?, version = version + 1 "
                "WHERE project_id = ? AND job_id = ? AND lease_id = ? AND fencing_token = ?",
                (state, self.project_id, claim.job_id, claim.lease_id, claim.fence),
            )
            return {"job_id": claim.job_id, "state": state}

        result = self.store.execute_idempotent(
            self.project_id, "local_dispatch_ack", idempotency_key,
            {"job_id": claim.job_id, "attempt_id": claim.attempt_id, "owner": claim.owner_id,
             "lease": claim.lease_id, "fence": claim.fence},
            apply,
        )
        if result.replayed:
            # The stored result is immutable. Fence it at its read position;
            # this path has made no writes even if another worker reclaimed it.
            with self.store.transaction() as connection:
                self._require(connection, claim, now)
        return DispatchAck(result.result["job_id"], result.result["state"], result.replayed)

    def _recover_attempt_lease(
        self, connection: sqlite3.Connection, claim: DispatchClaim, now: datetime,
    ) -> None:
        """Refresh an expired attempt fence only under a verified current job claim."""
        lease = connection.execute(
            """
            SELECT l.lease_id, l.fencing_token, l.expires_at FROM attempts a
            JOIN leases l ON l.project_id = a.project_id AND l.resource_type = 'attempt'
                AND l.resource_id = a.attempt_id AND l.lease_id = a.lease_id
                AND l.fencing_token = a.fencing_token
            WHERE a.project_id = ? AND a.attempt_id = ?
            """,
            (self.project_id, claim.attempt_id),
        ).fetchone()
        if lease is None:
            raise DomainError(ErrorCode.LEASE_LOST, "Dispatch attempt lease unavailable")
        if _time(datetime.fromisoformat(lease["expires_at"])) > _time(now):
            return
        previous = int(lease["fencing_token"])
        connection.execute(
            "UPDATE leases SET owner_id = ?, fencing_token = ?, expires_at = ?, version = version + 1 "
            "WHERE lease_id = ? AND project_id = ? AND fencing_token = ?",
            (self.owner_id, previous + 1, _time(now + self.scheduler.lease_ttl),
             lease["lease_id"], self.project_id, previous),
        )
        connection.execute(
            "UPDATE attempts SET fencing_token = ?, version = version + 1 "
            "WHERE attempt_id = ? AND project_id = ? AND lease_id = ? AND fencing_token = ?",
            (previous + 1, claim.attempt_id, self.project_id, lease["lease_id"], previous),
        )

    def _require(
        self, connection: sqlite3.Connection, claim: DispatchClaim, now: datetime,
    ) -> sqlite3.Row:
        stamp = _time(now)
        row = connection.execute(
            """
            SELECT j.state AS job_state, a.state AS attempt_state, l.expires_at
            FROM jobs j
            JOIN attempts a ON a.project_id = j.project_id AND j.job_id = 'dispatch:' || a.attempt_id
            JOIN leases l ON l.project_id = j.project_id AND l.resource_type = 'job'
                AND l.resource_id = j.job_id AND l.lease_id = j.lease_id
                AND l.fencing_token = j.fencing_token
            WHERE j.project_id = ? AND j.kind = 'dispatch' AND j.job_id = ?
                AND a.attempt_id = ? AND j.lease_id = ? AND j.fencing_token = ? AND l.owner_id = ?
            """,
            (self.project_id, claim.job_id, claim.attempt_id, claim.lease_id, claim.fence, self.owner_id),
        ).fetchone()
        if (
            claim.project_id != self.project_id or claim.owner_id != self.owner_id
            or type(claim.fence) is not int or claim.fence < 1 or row is None
            or _time(datetime.fromisoformat(row["expires_at"])) <= stamp
        ):
            raise DomainError(ErrorCode.LEASE_LOST, "Dispatch claim is missing, expired, or fenced")
        return row
