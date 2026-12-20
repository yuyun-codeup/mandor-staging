"""Deterministic local adapters used by the Phase 1 vertical slice."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from mandor_lab.domain.errors import DomainError, ErrorCode


@dataclass(frozen=True)
class TrackerTask:
    """The minimal task representation exposed by the fake tracker."""

    task_id: str
    title: str
    state: str = "ready"
    metadata: Mapping[str, str] = field(default_factory=dict)


class FakeTracker:
    """An in-memory tracker with deterministic, side-effect-free semantics."""

    def __init__(self) -> None:
        self._tasks: dict[str, TrackerTask] = {}

    def create_task(
        self,
        task_id: str,
        title: str,
        *,
        state: str = "ready",
        metadata: Mapping[str, str] | None = None,
    ) -> TrackerTask:
        if task_id in self._tasks:
            raise DomainError(
                ErrorCode.CONFLICT,
                "A tracker task with this id already exists",
                details={"task_id": task_id},
            )
        task = TrackerTask(task_id, title, state, dict(metadata or {}))
        self._tasks[task_id] = task
        return task

    def get_task(self, task_id: str) -> TrackerTask:
        try:
            return self._tasks[task_id]
        except KeyError as exc:
            raise DomainError(
                ErrorCode.NOT_FOUND,
                "Tracker task was not found",
                details={"task_id": task_id},
            ) from exc

    def set_state(self, task_id: str, state: str) -> TrackerTask:
        current = self.get_task(task_id)
        updated = TrackerTask(current.task_id, current.title, state, current.metadata)
        self._tasks[task_id] = updated
        return updated

    def list_tasks(self) -> tuple[TrackerTask, ...]:
        return tuple(self._tasks.values())


@dataclass(frozen=True)
class RunnerRequest:
    """The provider-neutral input accepted by the deterministic fake runner."""

    attempt_id: str
    command: tuple[str, ...]
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RunnerResult:
    """The deterministic result returned by the fake runner."""

    attempt_id: str
    status: str
    exit_code: int
    output: str
    external_handle: str


class FakeRunner:
    """A deterministic runner that never receives publisher credentials."""

    def __init__(self, *, exit_codes: Mapping[str, int] | None = None) -> None:
        self._exit_codes = dict(exit_codes or {})
        self._runs: dict[str, RunnerResult] = {}

    def run(self, request: RunnerRequest) -> RunnerResult:
        if any(
            "publisher" in key.lower()
            and any(marker in key.lower() for marker in ("token", "secret", "credential", "key"))
            for key in request.environment
        ):
            raise DomainError(
                ErrorCode.FORBIDDEN,
                "Runner environments cannot contain publisher credentials",
            )
        exit_code = self._exit_codes.get(request.attempt_id, 0)
        result = RunnerResult(
            request.attempt_id,
            "succeeded" if exit_code == 0 else "failed",
            exit_code,
            "fake runner completed",
            f"fake-run/{request.attempt_id}",
        )
        self._runs[request.attempt_id] = result
        return result

    def cancel(self, attempt_id: str) -> RunnerResult:
        result = RunnerResult(
            attempt_id,
            "cancelled",
            1,
            "fake runner cancelled",
            f"fake-run/{attempt_id}",
        )
        self._runs[attempt_id] = result
        return result

    def reconcile(self, attempt_id: str) -> RunnerResult | None:
        return self._runs.get(attempt_id)


@dataclass(frozen=True)
class Notification:
    """A notification payload retained by the fake notifier."""

    topic: str
    payload: Mapping[str, Any]


class FakeNotifier:
    """An in-memory notifier that can deterministically fail for retry tests."""

    def __init__(self) -> None:
        self.messages: list[Notification] = []
        self._failure: Exception | None = None

    def fail_next(self, error: Exception | None = None) -> None:
        self._failure = error or RuntimeError("fake notification failure")

    def send(self, notification: Notification) -> None:
        if self._failure is not None:
            error, self._failure = self._failure, None
            raise error
        self.messages.append(notification)


class LocalScm:
    """A tiny local SCM model with explicit expected-head checks."""

    def __init__(self) -> None:
        self._heads: dict[tuple[str, str], str] = {}

    def set_head(self, repository: str, ref: str, head: str) -> None:
        self._heads[(repository, ref)] = head

    def current_head(self, repository: str, ref: str) -> str:
        try:
            return self._heads[(repository, ref)]
        except KeyError as exc:
            raise DomainError(
                ErrorCode.NOT_FOUND,
                "SCM reference was not found",
                details={"repository": repository, "ref": ref},
            ) from exc

    def update_head(
        self,
        repository: str,
        ref: str,
        *,
        expected_head: str,
        new_head: str,
    ) -> str:
        observed = self.current_head(repository, ref)
        if observed != expected_head:
            raise DomainError(
                ErrorCode.TARGET_DRIFT,
                "SCM target head changed after review",
                details={"expected_head": expected_head, "observed_head": observed},
            )
        self._heads[(repository, ref)] = new_head
        return new_head


@dataclass(frozen=True)
class PublishRequest:
    """A reviewed-head publish request requiring a human gate."""

    reviewed_head: str
    expected_target_head: str
    repository: str
    target_ref: str
    approved: bool
    reviewer_actor_id: str | None = None
    approval_id: str | None = None


@dataclass(frozen=True)
class PublishResult:
    """The result of a local publish operation."""

    repository: str
    target_ref: str
    published_head: str
    reviewer_actor_id: str
    approval_id: str


class FakePublisher:
    """A local publisher that enforces approval and reviewed-head pinning."""

    def __init__(self, scm: LocalScm) -> None:
        self._scm = scm

    def publish(self, request: PublishRequest) -> PublishResult:
        if not request.approved or not request.reviewer_actor_id or not request.approval_id:
            raise DomainError(
                ErrorCode.POLICY_FAILED,
                "Publish requires a human approval with reviewer identity",
            )
        observed = self._scm.current_head(request.repository, request.target_ref)
        if observed != request.expected_target_head:
            raise DomainError(
                ErrorCode.TARGET_DRIFT,
                "SCM target head changed after review",
                details={
                    "expected_head": request.expected_target_head,
                    "observed_head": observed,
                },
            )
        self._scm.update_head(
            request.repository,
            request.target_ref,
            expected_head=request.expected_target_head,
            new_head=request.reviewed_head,
        )
        return PublishResult(
            request.repository,
            request.target_ref,
            request.reviewed_head,
            request.reviewer_actor_id,
            request.approval_id,
        )
