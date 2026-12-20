"""Managed-process runner contract and failure tests."""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.runners import (
    AmbiguousLaunch,
    CallbackEvent,
    CapabilityManifest,
    ManagedProcessRunner,
    ManagedProcessStore,
    RunnerCapability,
    RunnerRequest,
    RunnerState,
    map_provider_error,
    select_runner,
)


def _request(
    *,
    attempt_id: str = "attempt-1",
    key: str = "command-1",
    timeout: timedelta = timedelta(minutes=5),
    heartbeat_timeout: timedelta = timedelta(seconds=30),
) -> RunnerRequest:
    return RunnerRequest(
        attempt_id=attempt_id,
        idempotency_key=key,
        command=("python", "-c", "print('ok')"),
        timeout=timeout,
        heartbeat_timeout=heartbeat_timeout,
    )


def test_capability_gap_fails_closed_and_explicit_fallback_is_used() -> None:
    primary = ManagedProcessRunner(runner_id="primary", healthy=False)
    fallback = ManagedProcessRunner(runner_id="fallback")
    selection = select_runner(primary, {RunnerCapability.LAUNCH}, fallback=fallback)
    assert selection.runner is fallback
    assert selection.used_fallback is True

    with pytest.raises(DomainError) as unavailable:
        select_runner(primary, {RunnerCapability.LAUNCH})
    assert unavailable.value.code is ErrorCode.PROVIDER_UNAVAILABLE

    limited = type(
        "LimitedRunner",
        (),
        {
            "manifest": CapabilityManifest(
                "limited",
                "v1",
                frozenset({RunnerCapability.STATUS}),
            )
        },
    )()
    with pytest.raises(DomainError) as missing:
        select_runner(limited, {RunnerCapability.LAUNCH})
    assert missing.value.code is ErrorCode.MISSING_CAPABILITY


def test_launch_is_idempotent_across_runner_restart() -> None:
    store = ManagedProcessStore()
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    first_runner = ManagedProcessRunner(store=store)
    first = first_runner.launch(_request(), now=now)
    replay = first_runner.launch(_request(), now=now + timedelta(seconds=1))
    assert first.external_handle == replay.external_handle
    assert replay.replayed is True

    restarted = ManagedProcessRunner(store=store)
    after_restart = restarted.launch(_request(), now=now + timedelta(seconds=2))
    assert after_restart.external_handle == first.external_handle
    assert after_restart.replayed is True
    assert len(restarted.snapshot()) == 1


def test_ambiguous_launch_becomes_unknown_and_requires_recovery() -> None:
    runner = ManagedProcessRunner()
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    runner.fail_after_accept_once()
    with pytest.raises(AmbiguousLaunch) as ambiguous:
        runner.launch(_request(), now=now)
    handle = ambiguous.value.details["external_handle"]
    assert runner.status(handle, now=now).state is RunnerState.UNKNOWN
    assert runner.reconcile("attempt-1").state is RunnerState.UNKNOWN
    resumed = runner.resume(handle, now=now + timedelta(seconds=1))
    assert resumed.state is RunnerState.RUNNING


def test_heartbeat_timeout_and_process_timeout_are_distinct() -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    heartbeat_runner = ManagedProcessRunner()
    heartbeat = heartbeat_runner.launch(
        _request(heartbeat_timeout=timedelta(seconds=10)),
        now=now,
    )
    stale = heartbeat_runner.status(heartbeat.external_handle, now=now + timedelta(seconds=11))
    assert stale.state is RunnerState.UNKNOWN
    with pytest.raises(DomainError) as stale_heartbeat:
        heartbeat_runner.heartbeat(heartbeat.external_handle, now=now + timedelta(seconds=11))
    assert stale_heartbeat.value.code is ErrorCode.CONFLICT

    timeout_runner = ManagedProcessRunner()
    timed = timeout_runner.launch(
        _request(timeout=timedelta(seconds=5), heartbeat_timeout=timedelta(minutes=1)),
        now=now,
    )
    expired = timeout_runner.status(timed.external_handle, now=now + timedelta(seconds=6))
    assert expired.state is RunnerState.TIMED_OUT


def test_callback_contract_is_scoped_idempotent_and_monotonic() -> None:
    runner = ManagedProcessRunner()
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    launch = runner.launch(_request(), now=now)
    event = CallbackEvent(
        "attempt-1",
        launch.external_handle,
        RunnerState.SUCCEEDED,
        "delivery-1",
        "2026-12-20T12:00:01Z",
        exit_code=0,
    )
    succeeded = runner.callback(event)
    assert succeeded.state is RunnerState.SUCCEEDED
    replay = runner.callback(event)
    assert replay.replayed is True
    with pytest.raises(DomainError) as late:
        runner.callback(
            CallbackEvent(
                "attempt-1",
                launch.external_handle,
                RunnerState.RUNNING,
                "delivery-2",
                "2026-12-20T12:00:02Z",
            )
        )
    assert late.value.code is ErrorCode.INVALID_TRANSITION

    with pytest.raises(DomainError) as scope:
        runner.callback(
            CallbackEvent(
                "another-attempt",
                launch.external_handle,
                RunnerState.RUNNING,
                "delivery-3",
                "2026-12-20T12:00:03Z",
            )
        )
    assert scope.value.code is ErrorCode.CONFLICT


def test_opaque_input_and_duplicate_handle_guards() -> None:
    with pytest.raises(ValueError):
        RunnerRequest(
            attempt_id="attempt with spaces",
            idempotency_key="command-1",
            command=("echo", "ok"),
        )
    with pytest.raises(DomainError) as raw_command:
        RunnerRequest(
            attempt_id="attempt-raw",
            idempotency_key="command-raw",
            command=("echo", "token=raw"),
        )
    assert raw_command.value.code is ErrorCode.FORBIDDEN
    with pytest.raises(DomainError) as raw_metadata:
        RunnerRequest(
            attempt_id="attempt-meta",
            idempotency_key="command-meta",
            command=("echo", "ok"),
            metadata={"private_key": "raw"},
        )
    assert raw_metadata.value.code is ErrorCode.FORBIDDEN

    runner = ManagedProcessRunner()
    runner.launch(_request(attempt_id="attempt-handle", key="command-handle"))
    with pytest.raises(DomainError) as duplicate:
        runner.launch(_request(attempt_id="attempt-handle", key="command-handle-2"))
    assert duplicate.value.code is ErrorCode.CONFLICT


def test_cancel_resume_and_retention_policy_gate() -> None:
    runner = ManagedProcessRunner()
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    launch = runner.launch(_request(), now=now)
    cancelled = runner.cancel(launch.external_handle, now=now + timedelta(seconds=1))
    assert cancelled.state is RunnerState.CANCELLED
    assert runner.cancel(launch.external_handle, now=now + timedelta(seconds=2)).state is RunnerState.CANCELLED

    with pytest.raises(DomainError) as retention:
        RunnerRequest(
            attempt_id="a",
            idempotency_key="b",
            command=("echo", "x"),
            retention_acknowledged=False,
        )
    assert retention.value.code is ErrorCode.POLICY_FAILED


def test_provider_errors_are_stable_and_safe() -> None:
    rate = map_provider_error(429, retry_after_seconds=17)
    assert rate.code is ErrorCode.PROVIDER_RATE_LIMITED
    assert rate.retryable is True
    assert rate.details["retry_after_seconds"] == 17

    auth = map_provider_error(401)
    assert auth.code is ErrorCode.PROVIDER_AUTH_FAILED
    unavailable = map_provider_error(503)
    assert unavailable.code is ErrorCode.PROVIDER_UNAVAILABLE
    assert unavailable.retryable is True


def test_runner_surface_excludes_workflow_tracker_and_publish_material() -> None:
    names = {item.name for item in fields(RunnerRequest)}
    assert "workflow_state" not in names
    assert "tracker_mutation" not in names
    assert "publish_credential" not in names
    runner = ManagedProcessRunner()
    assert not hasattr(runner, "publish")
    assert not hasattr(runner, "set_workflow_state")
    assert not hasattr(runner, "update_tracker")
