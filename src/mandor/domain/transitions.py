"""Executable lifecycle transition tables."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import TypeVar

from .errors import DomainError, ErrorCode
from .states import (
    AttemptState,
    GateState,
    PublishState,
    RunState,
    StepState,
    TaskState,
)

StateT = TypeVar("StateT", bound=StrEnum)

TRANSITIONS: Mapping[type[StrEnum], Mapping[StrEnum, frozenset[StrEnum]]] = {
    TaskState: {
        TaskState.READY: frozenset({TaskState.CLAIMED, TaskState.CANCELLED}),
        TaskState.CLAIMED: frozenset({TaskState.RUNNING, TaskState.CANCELLED}),
        TaskState.RUNNING: frozenset({TaskState.REVIEW, TaskState.FAILED, TaskState.CANCELLED}),
        TaskState.REVIEW: frozenset({TaskState.RUNNING, TaskState.PUBLISHED, TaskState.FAILED}),
        TaskState.PUBLISHED: frozenset(),
        TaskState.FAILED: frozenset({TaskState.READY, TaskState.CANCELLED}),
        TaskState.CANCELLED: frozenset(),
    },
    RunState: {
        RunState.PENDING: frozenset({RunState.RUNNING, RunState.CANCELLED}),
        RunState.RUNNING: frozenset({RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED}),
        RunState.SUCCEEDED: frozenset(),
        RunState.FAILED: frozenset({RunState.PENDING, RunState.CANCELLED}),
        RunState.CANCELLED: frozenset(),
    },
    StepState: {
        StepState.PENDING: frozenset({StepState.READY, StepState.BLOCKED, StepState.CANCELLED}),
        StepState.READY: frozenset({StepState.RUNNING, StepState.BLOCKED, StepState.CANCELLED}),
        StepState.RUNNING: frozenset(
            {StepState.WAITING_GATE, StepState.SUCCEEDED, StepState.FAILED, StepState.CANCELLED}
        ),
        StepState.WAITING_GATE: frozenset(
            {StepState.RUNNING, StepState.SUCCEEDED, StepState.FAILED, StepState.BLOCKED}
        ),
        StepState.SUCCEEDED: frozenset(),
        StepState.BLOCKED: frozenset({StepState.READY, StepState.CANCELLED}),
        StepState.FAILED: frozenset({StepState.READY, StepState.CANCELLED}),
        StepState.CANCELLED: frozenset(),
    },
    AttemptState: {
        AttemptState.PENDING: frozenset({AttemptState.DISPATCHING, AttemptState.CANCELLED}),
        AttemptState.DISPATCHING: frozenset(
            {
                AttemptState.PENDING,
                AttemptState.DISPATCHED,
                AttemptState.UNKNOWN,
                AttemptState.FAILED,
                AttemptState.CANCELLED,
            }
        ),
        AttemptState.DISPATCHED: frozenset(
            {AttemptState.RUNNING, AttemptState.UNKNOWN, AttemptState.CANCELLED}
        ),
        AttemptState.RUNNING: frozenset(
            {
                AttemptState.SUCCEEDED,
                AttemptState.FAILED,
                AttemptState.TIMED_OUT,
                AttemptState.CANCELLED,
                AttemptState.UNKNOWN,
            }
        ),
        AttemptState.UNKNOWN: frozenset({AttemptState.RECONCILING, AttemptState.CANCELLED}),
        AttemptState.RECONCILING: frozenset(
            {
                AttemptState.DISPATCHED,
                AttemptState.RUNNING,
                AttemptState.SUCCEEDED,
                AttemptState.FAILED,
                AttemptState.CANCELLED,
            }
        ),
        AttemptState.SUCCEEDED: frozenset(),
        AttemptState.FAILED: frozenset({AttemptState.PENDING}),
        AttemptState.TIMED_OUT: frozenset({AttemptState.PENDING, AttemptState.CANCELLED}),
        AttemptState.CANCELLED: frozenset(),
    },
    GateState: {
        GateState.WAITING: frozenset({GateState.APPROVED, GateState.REJECTED}),
        GateState.APPROVED: frozenset(),
        GateState.REJECTED: frozenset(),
    },
    PublishState: {
        PublishState.QUEUED: frozenset({PublishState.RUNNING, PublishState.UNKNOWN}),
        PublishState.RUNNING: frozenset(
            {PublishState.SUCCEEDED, PublishState.FAILED, PublishState.UNKNOWN}
        ),
        PublishState.UNKNOWN: frozenset({PublishState.RECONCILING}),
        PublishState.RECONCILING: frozenset(
            {PublishState.RUNNING, PublishState.SUCCEEDED, PublishState.FAILED}
        ),
        PublishState.SUCCEEDED: frozenset(),
        PublishState.FAILED: frozenset({PublishState.QUEUED}),
    },
}


def transition(current: StateT, target: StateT) -> StateT:
    """Validate and return a legal lifecycle transition."""
    table = TRANSITIONS.get(type(current))
    if table is None or type(target) is not type(current):
        raise DomainError(
            ErrorCode.INVALID_TRANSITION,
            "state type does not have a transition table",
        )
    if target not in table.get(current, frozenset()):
        raise DomainError(
            ErrorCode.INVALID_TRANSITION,
            f"invalid transition: {current.value} -> {target.value}",
            details={"from": current.value, "to": target.value},
        )
    return target