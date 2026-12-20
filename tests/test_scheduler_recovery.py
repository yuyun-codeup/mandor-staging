from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.scheduler import (
    FakeDispatcher,
    LaunchStatus,
    Scheduler,
)
from mandor_lab.storage.sqlite import SQLiteStore


def make_scheduler() -> tuple[SQLiteStore, Scheduler]:
    store = SQLiteStore.open()
    store.create_project("project", "Test project")
    store.create_task("task", "project", "Task")
    store.create_run("run", "project", "task", state="running")
    store.create_step("step", "project", "run", state="ready")
    return store, Scheduler(store, owner_id="worker")


def test_schedule_is_durable_and_idempotent() -> None:
    store, scheduler = make_scheduler()
    try:
        first = scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-1",
            attempt_id="attempt-1",
        )
        replay = scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-1",
            attempt_id="different-id",
        )
        assert first.attempt_id == replay.attempt_id == "attempt-1"
        assert store.fetch_one("jobs", "dispatch:attempt-1")["state"] == "pending"
        assert store.fetch_one("outbox_events", "outbox:dispatch:attempt-1") is not None
    finally:
        store.close()


def test_ambiguous_launch_reconciles_without_duplicate_launch() -> None:
    store, scheduler = make_scheduler()
    try:
        scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-2",
            attempt_id="attempt-2",
        )
        dispatcher = FakeDispatcher()
        dispatcher.fail_after_accept = True
        assert scheduler.dispatch_attempt("attempt-2", dispatcher) is AttemptState.UNKNOWN
        assert len(dispatcher.launches) == 1
        dispatcher.fail_after_accept = False
        assert scheduler.reconcile_attempt("attempt-2", dispatcher) is AttemptState.DISPATCHED
        assert len(dispatcher.launches) == 1
    finally:
        store.close()


def test_crash_before_provider_call_returns_to_pending_for_safe_retry() -> None:
    store, scheduler = make_scheduler()
    try:
        scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-before-call",
            attempt_id="attempt-before-call",
        )
        dispatcher = FakeDispatcher()
        dispatcher.fail_before_accept = True
        assert scheduler.dispatch_attempt("attempt-before-call", dispatcher) is AttemptState.PENDING
        assert dispatcher.launches == {}
        dispatcher.fail_before_accept = False
        assert scheduler.dispatch_attempt("attempt-before-call", dispatcher) is AttemptState.DISPATCHED
        assert len(dispatcher.launches) == 1
    finally:
        store.close()


def test_duplicate_and_out_of_order_callbacks() -> None:
    store, scheduler = make_scheduler()
    try:
        scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-3",
            attempt_id="attempt-3",
        )
        dispatcher = FakeDispatcher()
        scheduler.dispatch_attempt("attempt-3", dispatcher)
        assert scheduler.apply_callback(
            "attempt-3",
            external_handle="fake:attempt-3",
            status=LaunchStatus.RUNNING,
        ) is AttemptState.RUNNING
        assert scheduler.apply_callback(
            "attempt-3",
            external_handle="fake:attempt-3",
            status=LaunchStatus.RUNNING,
        ) is AttemptState.RUNNING
        scheduler.apply_callback(
            "attempt-3",
            external_handle="fake:attempt-3",
            status=LaunchStatus.SUCCEEDED,
        )
        with pytest.raises(DomainError) as error:
            scheduler.apply_callback(
                "attempt-3",
                external_handle="fake:attempt-3",
                status=LaunchStatus.RUNNING,
            )
        assert error.value.code is ErrorCode.INVALID_TRANSITION
    finally:
        store.close()


def test_recovery_marks_dispatch_without_handle_unknown_and_stale_fence_is_rejected() -> None:
    store, scheduler = make_scheduler()
    try:
        scheduled = scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-4",
            attempt_id="attempt-4",
        )
        row = store.fetch_one("attempts", "attempt-4")
        assert row is not None
        scheduler._set_attempt_state(row, AttemptState.DISPATCHING)
        assert "dispatch:attempt-4" in scheduler.recovery_scan(project_id="project")
        assert store.fetch_one("attempts", "attempt-4")["state"] == "unknown"
        with pytest.raises(DomainError) as error:
            store.fenced_compare_and_set(
                "attempts",
                "attempt-4",
                int(store.fetch_one("attempts", "attempt-4")["version"]),
                scheduled.lease.fencing_token - 1,
                {"state": "reconciling"},
                project_id="project",
            )
        assert error.value.code is ErrorCode.LEASE_LOST
    finally:
        store.close()


def test_expired_lease_is_returned_for_recovery() -> None:
    store, scheduler = make_scheduler()
    try:
        past = datetime.now(UTC) - timedelta(minutes=10)
        scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="actor",
            idempotency_key="command-5",
            attempt_id="attempt-5",
            now=past,
        )
        assert "dispatch:attempt-5" in scheduler.recovery_scan(
            project_id="project", now=datetime.now(UTC)
        )
    finally:
        store.close()
