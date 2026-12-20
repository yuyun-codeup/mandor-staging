"""Test canonical lifecycle transition tables."""

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import (
    AttemptState,
    GateState,
    PublishState,
    RunState,
    StepState,
    TaskState,
)
from mandor_lab.domain.transitions import transition


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (TaskState.READY, TaskState.CLAIMED),
        (RunState.PENDING, RunState.RUNNING),
        (StepState.READY, StepState.RUNNING),
        (AttemptState.DISPATCHING, AttemptState.UNKNOWN),
        (AttemptState.UNKNOWN, AttemptState.RECONCILING),
        (GateState.WAITING, GateState.APPROVED),
        (PublishState.QUEUED, PublishState.RUNNING),
    ],
)
def test_legal_transitions_are_accepted(current, target) -> None:
    assert transition(current, target) is target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (TaskState.PUBLISHED, TaskState.READY),
        (RunState.SUCCEEDED, RunState.RUNNING),
        (StepState.SUCCEEDED, StepState.RUNNING),
        (AttemptState.SUCCEEDED, AttemptState.RUNNING),
        (GateState.APPROVED, GateState.WAITING),
        (PublishState.SUCCEEDED, PublishState.RUNNING),
    ],
)
def test_terminal_or_invalid_transitions_are_rejected(current, target) -> None:
    with pytest.raises(DomainError) as exc_info:
        transition(current, target)
    assert exc_info.value.code is ErrorCode.INVALID_TRANSITION


def test_cross_aggregate_transition_is_rejected() -> None:
    with pytest.raises(DomainError) as exc_info:
        transition(TaskState.READY, RunState.RUNNING)
    assert exc_info.value.code is ErrorCode.INVALID_TRANSITION


def test_invalid_transition_exposes_safe_details() -> None:
    with pytest.raises(DomainError) as exc_info:
        transition(TaskState.PUBLISHED, TaskState.READY)
    assert exc_info.value.details == {"from": "published", "to": "ready"}
