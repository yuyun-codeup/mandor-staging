"""Purely simulate reviewed topology, partial fixture changes, and recovery."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, replace
from enum import StrEnum

from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology, TopologyDrift

_MAX_REPOSITORIES = 8
_MAX_STEPS = 8
_MAX_EVENTS = 32
_MAX_ATTEMPTS = 2
_MARKER = re.compile(r"fixture-marker-[a-z0-9][a-z0-9-]{0,35}")
_REF = re.compile(r"refs/fixture/[a-z0-9][a-z0-9._/-]{0,95}")


def _valid_marker(value: str) -> bool:
    return isinstance(value, str) and _MARKER.fullmatch(value) is not None


def _validate_topology(topology: ReviewedTopology) -> None:
    if (
        not isinstance(topology, ReviewedTopology)
        or not topology.project.startswith("fixture-")
        or not topology.revision.startswith("fixture-")
        or len(topology.repositories) > _MAX_REPOSITORIES
        or any(
            not pin.key.startswith("fixture-") or not _REF.fullmatch(pin.ref)
            for pin in topology.repositories
        )
    ):
        raise ValueError("dummy_topology_required")


class Action(StrEnum):
    ADVANCE = "advance"
    RECONCILE = "reconcile"
    ROLLBACK = "rollback"


class Outcome(StrEnum):
    APPLIED = "applied"
    REJECTED = "rejected"
    AMBIGUOUS = "ambiguous"


class Phase(StrEnum):
    BLOCKED = "blocked"
    PREPARED = "prepared"
    PARTIAL = "partial"
    UNKNOWN = "unknown"
    RETRYABLE = "retryable"
    RECOVERY_REQUIRED = "recovery_required"
    FAILED = "failed"
    SUCCEEDED = "succeeded"
    ROLLED_BACK = "rolled_back"


@dataclass(frozen=True, slots=True)
class FixtureStep:
    target: str
    after: str

    def __post_init__(self) -> None:
        if not isinstance(self.target, str) or not _valid_marker(self.after):
            raise ValueError("invalid_fixture_step")


@dataclass(frozen=True, slots=True)
class FixturePlan:
    reviewed: ReviewedTopology
    initial_marker: str
    steps: tuple[FixtureStep, ...]

    def __post_init__(self) -> None:
        _validate_topology(self.reviewed)
        if not _valid_marker(self.initial_marker):
            raise ValueError("invalid_initial_marker")
        if (
            not isinstance(self.steps, tuple)
            or not 1 <= len(self.steps) <= _MAX_STEPS
            or any(not isinstance(step, FixtureStep) for step in self.steps)
        ):
            raise ValueError("invalid_immutable_steps")
        known = {pin.key: pin.role for pin in self.reviewed.repositories}
        markers = {self.initial_marker}
        for step in self.steps:
            if step.target not in known:
                raise ValueError("unreviewed_target")
            if known[step.target] is RepositoryRole.DEPENDENCY:
                raise ValueError("dependency_read_only")
            if step.after in markers:
                raise ValueError("duplicate_fixture_marker")
            markers.add(step.after)

    def marker_at(self, applied: int) -> str:
        return self.initial_marker if applied == 0 else self.steps[applied - 1].after


@dataclass(frozen=True, slots=True)
class FixtureEvent:
    action: Action
    observed: ReviewedTopology
    step: int | None = None
    outcome: Outcome | None = None
    marker: str | None = None

    def __post_init__(self) -> None:
        _validate_topology(self.observed)
        if not isinstance(self.action, Action):
            raise ValueError("invalid_fixture_action")
        if self.marker is not None and not _valid_marker(self.marker):
            raise ValueError("invalid_observed_marker")
        if self.action is Action.ROLLBACK:
            if self.step is not None or self.outcome is not None:
                raise ValueError("invalid_rollback_evidence")
        elif type(self.step) is not int or not 1 <= self.step <= _MAX_STEPS:
            raise ValueError("invalid_fixture_step_number")
        elif self.action is Action.ADVANCE:
            if not isinstance(self.outcome, Outcome) or self.marker is not None:
                raise ValueError("invalid_advance_evidence")
        elif self.outcome is not None:
            raise ValueError("reconciliation_needs_marker_not_outcome")


@dataclass(frozen=True, slots=True)
class _State:
    phase: Phase = Phase.PREPARED
    applied: int = 0
    attempts: int = 0
    retries: int = 0
    unresolved: bool = False
    rolled_back: int = 0


@dataclass(frozen=True, slots=True)
class Transition:
    index: int
    action: str
    phase: Phase
    reason: str
    applied: int

    def safe_dict(self) -> dict:
        return {
            "index": self.index,
            "action": self.action,
            "phase": self.phase.value,
            "reason": self.reason,
            "applied_steps": self.applied,
        }


@dataclass(frozen=True, slots=True)
class FixtureReport:
    phase: Phase
    applied: int
    retries: int
    unresolved: bool
    rolled_back: int
    transitions: tuple[Transition, ...]

    def safe_dict(self) -> dict:
        recovery = self.unresolved or self.phase is Phase.RECOVERY_REQUIRED or (
            self.phase is Phase.BLOCKED and self.applied > 0
        )
        return {
            "schema_version": 1,
            "evidence_class": "synthetic-only",
            "phase": self.phase.value,
            "applied_steps": self.applied,
            "retries": self.retries,
            "unresolved_change": self.unresolved,
            "rolled_back_steps": self.rolled_back,
            "recovery_needed": recovery,
            "external_effects": False,
            "cross_repository_atomic": False,
            "transitions": [row.safe_dict() for row in self.transitions],
        }


def _applied(plan: FixturePlan, state: _State) -> _State:
    applied = state.applied + 1
    phase = Phase.SUCCEEDED if applied == len(plan.steps) else Phase.PARTIAL
    return replace(state, applied=applied, phase=phase, attempts=0, unresolved=False)


def _known_no_change(state: _State) -> _State:
    if state.attempts < _MAX_ATTEMPTS:
        phase = Phase.RETRYABLE
    else:
        phase = Phase.RECOVERY_REQUIRED if state.applied else Phase.FAILED
    return replace(state, phase=phase, unresolved=False)


def _transition(plan: FixturePlan, state: _State, event: FixtureEvent) -> tuple[_State, str]:
    if state.phase is Phase.BLOCKED:
        return state, "blocked_no_change"
    try:
        plan.reviewed.plan_reads(event.observed)
    except TopologyDrift:
        return replace(state, phase=Phase.BLOCKED), "reviewed_pins_drift"
    if state.phase in (Phase.SUCCEEDED, Phase.FAILED, Phase.ROLLED_BACK):
        return state, "terminal_no_change"

    if state.unresolved:
        if event.action is not Action.RECONCILE or event.step != state.applied + 1:
            return state, "reconciliation_required"
        if event.marker is None:
            return state, "evidence_unavailable"
        if event.marker == plan.marker_at(state.applied + 1):
            return _applied(plan, state), "reconciled_as_applied"
        if event.marker == plan.marker_at(state.applied):
            return _known_no_change(state), "reconciled_as_not_applied"
        return state, "unrelated_marker"

    if event.action is Action.ROLLBACK:
        if state.applied == 0:
            return state, "nothing_to_roll_back"
        if event.marker != plan.marker_at(state.applied):
            return replace(state, phase=Phase.RECOVERY_REQUIRED), "rollback_marker_mismatch"
        return replace(
            state, phase=Phase.ROLLED_BACK, applied=0, rolled_back=state.applied,
        ), "simulated_rollback"

    if state.phase is Phase.RECOVERY_REQUIRED:
        return state, "recovery_required"
    if event.action is not Action.ADVANCE:
        return state, "nothing_to_reconcile"
    if event.step != state.applied + 1:
        return state, "unexpected_step"
    attempted = replace(
        state, attempts=state.attempts + 1, retries=state.retries + int(state.attempts > 0),
    )
    if event.outcome is Outcome.AMBIGUOUS:
        return replace(attempted, phase=Phase.UNKNOWN, unresolved=True), "simulated_ambiguous"
    if event.outcome is Outcome.APPLIED:
        return _applied(plan, attempted), "simulated_applied"
    return _known_no_change(attempted), "simulated_rejected"


def simulate(
    plan: FixturePlan, observed: ReviewedTopology, events: tuple[FixtureEvent, ...],
) -> FixtureReport:
    """Apply an immutable event tuple in memory; never infer or execute an external change."""
    if not isinstance(plan, FixturePlan):
        raise TypeError("fixture_plan_required")
    _validate_topology(observed)
    if (
        not isinstance(events, tuple)
        or len(events) > _MAX_EVENTS
        or any(not isinstance(event, FixtureEvent) for event in events)
    ):
        raise ValueError("invalid_immutable_events")
    state = _State()
    try:
        plan.reviewed.plan_reads(observed)
        reason = "reviewed_pins_match"
    except TopologyDrift:
        state = replace(state, phase=Phase.BLOCKED)
        reason = "reviewed_pins_drift"
    history = [Transition(0, "prepare", state.phase, reason, 0)]
    for index, event in enumerate(events, start=1):
        state, reason = _transition(plan, state, event)
        history.append(Transition(index, event.action.value, state.phase, reason, state.applied))
    return FixtureReport(
        state.phase, state.applied, state.retries, state.unresolved,
        state.rolled_back, tuple(history),
    )


def main() -> int:
    """Print self-contained dummy scenarios. No input paths, credentials, or SCM commands."""
    if sys.argv[1:]:
        print('{"status": "invalid_arguments"}')
        return 2
    app = RepositoryPin("fixture-app", RepositoryRole.PRIMARY, "refs/fixture/app", "a" * 40)
    lib = RepositoryPin("fixture-lib", RepositoryRole.DEPENDENCY, "refs/fixture/lib", "b" * 40)
    top = ReviewedTopology("fixture-project", "fixture-v1", (app, lib))
    plan = FixturePlan(
        top, "fixture-marker-start",
        (FixtureStep(app.key, "fixture-marker-1"), FixtureStep(app.key, "fixture-marker-2")),
    )
    first = FixtureEvent(Action.ADVANCE, top, step=1, outcome=Outcome.APPLIED)
    second = FixtureEvent(Action.ADVANCE, top, step=2, outcome=Outcome.APPLIED)
    failed = replace(second, outcome=Outcome.REJECTED)
    ambiguous = replace(second, outcome=Outcome.AMBIGUOUS)
    resolved = FixtureEvent(Action.RECONCILE, top, step=2, marker=plan.marker_at(2))
    rollback = FixtureEvent(Action.ROLLBACK, top, marker=plan.marker_at(1))
    drift = replace(top, repositories=(app, replace(lib, head="c" * 40)))
    reports = {
        "success": simulate(plan, top, (first, second)),
        "partial": simulate(plan, top, (first,)),
        "unknown": simulate(plan, top, (first, ambiguous, second)),
        "retry": simulate(plan, top, (first, failed, second)),
        "reconciliation": simulate(plan, top, (first, ambiguous, resolved)),
        "rollback": simulate(plan, top, (first, failed, failed, rollback)),
        "drift": simulate(plan, top, (first, replace(second, observed=drift))),
    }
    public = {name: report.safe_dict() for name, report in reports.items()}
    print(json.dumps(public, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
