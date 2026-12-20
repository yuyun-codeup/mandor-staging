"""Deterministic managed-process runner for the local/fake slice."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from mandor_lab.domain.errors import DomainError, ErrorCode

from .contracts import (
    CallbackEvent,
    CapabilityManifest,
    LaunchResult,
    ProcessStatus,
    RunnerCapability,
    RunnerRequest,
    RunnerState,
)


class AmbiguousLaunch(DomainError):
    """Raised after a local process was accepted but acceptance is unproven."""

    def __init__(self, *, attempt_id: str, external_handle: str) -> None:
        super().__init__(
            ErrorCode.AMBIGUOUS_REQUEST,
            "Runner launch acceptance is ambiguous",
            details={"attempt_id": attempt_id, "external_handle": external_handle},
        )


@dataclass
class _ProcessRecord:
    attempt_id: str
    idempotency_key: str
    external_handle: str
    state: RunnerState
    heartbeat_at: datetime
    deadline_at: datetime
    heartbeat_timeout_seconds: float
    exit_code: int | None = None
    deliveries: set[str] = field(default_factory=set)


class ManagedProcessStore:
    """Small durable-in-process store that survives runner object restarts."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._by_key: dict[str, _ProcessRecord] = {}
        self._by_handle: dict[str, _ProcessRecord] = {}

    def get_by_key(self, key: str) -> _ProcessRecord | None:
        with self._lock:
            return self._by_key.get(key)

    def get_by_handle(self, handle: str) -> _ProcessRecord | None:
        with self._lock:
            return self._by_handle.get(handle)

    def add(self, record: _ProcessRecord) -> None:
        with self._lock:
            if record.idempotency_key in self._by_key:
                raise DomainError(ErrorCode.CONFLICT, "Runner idempotency key already exists")
            if record.external_handle in self._by_handle:
                raise DomainError(ErrorCode.CONFLICT, "Runner external handle already exists")
            self._by_key[record.idempotency_key] = record
            self._by_handle[record.external_handle] = record

    def records(self) -> tuple[_ProcessRecord, ...]:
        with self._lock:
            return tuple(self._by_key.values())


class ManagedProcessRunner:
    """Lifecycle contract with timeout, heartbeat, ambiguity, and replay safety.

    The runner owns only process records. It does not know workflow state,
    tracker APIs, SCM, publish credentials, or canonical task transitions.
    """

    def __init__(
        self,
        *,
        store: ManagedProcessStore | None = None,
        runner_id: str = "managed-local",
        healthy: bool = True,
    ) -> None:
        self.store = store or ManagedProcessStore()
        self.manifest = CapabilityManifest(
            runner_id=runner_id,
            api_version="v1",
            capabilities=frozenset(RunnerCapability),
            healthy=healthy,
            account_ref="local",
            retention_policy="ephemeral",
        )
        self._fail_before_accept = False
        self._fail_after_accept = False

    def fail_before_accept_once(self) -> None:
        self._fail_before_accept = True

    def fail_after_accept_once(self) -> None:
        self._fail_after_accept = True

    def launch(self, request: RunnerRequest, *, now: datetime | None = None) -> LaunchResult:
        self.manifest.require({RunnerCapability.LAUNCH})
        current = _utc(now)
        existing = self.store.get_by_key(request.idempotency_key)
        if existing is not None:
            return self._result(existing, replayed=True)

        if self._fail_before_accept:
            self._fail_before_accept = False
            raise DomainError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Managed process could not be started",
                retryable=True,
            )

        external_handle = f"{self.manifest.runner_id}:{request.attempt_id}"
        record = _ProcessRecord(
            attempt_id=request.attempt_id,
            idempotency_key=request.idempotency_key,
            external_handle=external_handle,
            state=RunnerState.RUNNING,
            heartbeat_at=current,
            deadline_at=current + request.timeout,
            heartbeat_timeout_seconds=request.heartbeat_timeout.total_seconds(),
        )
        self.store.add(record)
        if self._fail_after_accept:
            self._fail_after_accept = False
            record.state = RunnerState.UNKNOWN
            raise AmbiguousLaunch(
                attempt_id=record.attempt_id,
                external_handle=record.external_handle,
            )
        return self._result(record)

    def status(self, handle: str, *, now: datetime | None = None) -> ProcessStatus:
        self.manifest.require({RunnerCapability.STATUS})
        record = self._record(handle)
        self._expire_if_needed(record, _utc(now))
        return self._status(record)

    def cancel(self, handle: str, *, now: datetime | None = None) -> ProcessStatus:
        self.manifest.require({RunnerCapability.CANCEL})
        record = self._record(handle)
        self._expire_if_needed(record, _utc(now))
        if record.state not in _TERMINAL:
            record.state = RunnerState.CANCELLED
        return self._status(record)

    def resume(self, handle: str, *, now: datetime | None = None) -> ProcessStatus:
        self.manifest.require({RunnerCapability.RESUME})
        record = self._record(handle)
        current = _utc(now)
        if record.state in {RunnerState.UNKNOWN, RunnerState.RECONCILING, RunnerState.QUEUED}:
            record.state = RunnerState.RUNNING
            record.heartbeat_at = current
        return self._status(record)

    def heartbeat(self, handle: str, *, now: datetime | None = None) -> ProcessStatus:
        self.manifest.require({RunnerCapability.HEARTBEAT})
        record = self._record(handle)
        current = _utc(now)
        self._expire_if_needed(record, current)
        if record.state is RunnerState.RUNNING:
            record.heartbeat_at = current
        elif record.state in {RunnerState.UNKNOWN, RunnerState.RECONCILING}:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Heartbeat cannot revive an ambiguous process; reconcile or resume explicitly",
                retryable=True,
                details={"external_handle": handle},
            )
        return self._status(record)

    def callback(self, event: CallbackEvent) -> ProcessStatus:
        self.manifest.require({RunnerCapability.CALLBACK})
        record = self._record(event.external_handle)
        if record.attempt_id != event.attempt_id:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Callback attempt does not match the runner handle",
            )
        if event.delivery_id in record.deliveries:
            return self._status(record, replayed=True)
        record.deliveries.add(event.delivery_id)
        if event.state is record.state:
            return self._status(record, replayed=True)
        if record.state in _TERMINAL:
            raise DomainError(
                ErrorCode.INVALID_TRANSITION,
                "Callback arrived after the process reached a terminal state",
                details={"external_handle": event.external_handle},
            )
        if event.state not in _ALLOWED_TRANSITIONS.get(record.state, set()):
            raise DomainError(
                ErrorCode.INVALID_TRANSITION,
                "Callback state is not valid for the current process state",
            )
        record.state = event.state
        if event.exit_code is not None:
            record.exit_code = event.exit_code
        return self._status(record)

    def reconcile(self, attempt_id: str) -> ProcessStatus | None:
        for record in self.store.records():
            if record.attempt_id == attempt_id:
                return self._status(record)
        return None

    def snapshot(self) -> tuple[dict[str, Any], ...]:
        """Return restart-safe evidence without command or credential material."""

        return tuple(self._status(record).safe_dict() for record in self.store.records())

    def _record(self, handle: str) -> _ProcessRecord:
        record = self.store.get_by_handle(handle)
        if record is None:
            raise DomainError(
                ErrorCode.NOT_FOUND,
                "Managed process handle was not found",
                details={"external_handle": handle},
            )
        return record

    def _expire_if_needed(self, record: _ProcessRecord, now: datetime) -> None:
        if record.state is not RunnerState.RUNNING:
            return
        if now >= record.deadline_at:
            record.state = RunnerState.TIMED_OUT
            return
        if (now - record.heartbeat_at).total_seconds() > record.heartbeat_timeout_seconds:
            record.state = RunnerState.UNKNOWN

    def _result(self, record: _ProcessRecord, *, replayed: bool = False) -> LaunchResult:
        return LaunchResult(
            record.attempt_id,
            record.external_handle,
            record.state,
            replayed,
        )

    def _status(self, record: _ProcessRecord, *, replayed: bool = False) -> ProcessStatus:
        return ProcessStatus(
            record.attempt_id,
            record.external_handle,
            record.state,
            _timestamp(record.heartbeat_at),
            _timestamp(record.deadline_at),
            record.exit_code,
            replayed,
        )


_TERMINAL = {
    RunnerState.SUCCEEDED,
    RunnerState.FAILED,
    RunnerState.CANCELLED,
    RunnerState.TIMED_OUT,
}
_ALLOWED_TRANSITIONS: dict[RunnerState, set[RunnerState]] = {
    RunnerState.QUEUED: {RunnerState.RUNNING, RunnerState.CANCELLED, RunnerState.UNKNOWN},
    RunnerState.RUNNING: {
        RunnerState.SUCCEEDED,
        RunnerState.FAILED,
        RunnerState.CANCELLED,
        RunnerState.TIMED_OUT,
        RunnerState.UNKNOWN,
        RunnerState.RECONCILING,
    },
    RunnerState.UNKNOWN: {
        RunnerState.RUNNING,
        RunnerState.SUCCEEDED,
        RunnerState.FAILED,
        RunnerState.CANCELLED,
        RunnerState.RECONCILING,
    },
    RunnerState.RECONCILING: {
        RunnerState.RUNNING,
        RunnerState.SUCCEEDED,
        RunnerState.FAILED,
        RunnerState.CANCELLED,
    },
}


def _utc(value: datetime | None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("runner timestamps must be timezone-aware")
    return current.astimezone(UTC)


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
