"""Provider-neutral atomic publish planning and recovery simulation.

This module is intentionally local/fake-only. It plans against reviewed repository
pins but never resolves a remote, opens a worktree, invokes SCM, or grants
publish authority. A real provider adapter must be a separate capability.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, replace
from enum import StrEnum

from mandor.repo_topology import (
    RepositoryPin,
    RepositoryRole,
    ReviewedTopology,
    TopologyDrift,
)

_MAX_STEPS = 8
_MAX_EVENTS = 32
_ALIAS = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_HEAD = re.compile(r"[0-9a-f]{40,64}")
_MARKER = re.compile(r"fixture-marker-[a-z0-9][a-z0-9-]{0,35}")


class PublishPolicy(StrEnum):
    HUMAN_REVIEW_ONLY = "human_review_only"
    SIMULATE_ONLY = "simulate_only"


class PublishPhase(StrEnum):
    PREPARED = "prepared"
    PARTIAL = "partial"
    RETRYABLE = "retryable"
    UNKNOWN = "unknown"
    RECONCILING = "reconciling"
    SUCCEEDED = "succeeded"
    ROLLED_BACK = "rolled_back"
    BLOCKED = "blocked"
    HOLD = "hold"


class PublishAction(StrEnum):
    COMMIT = "commit"
    RECONCILE = "reconcile"
    ROLLBACK = "rollback"


class CommitOutcome(StrEnum):
    APPLIED = "applied"
    REJECTED = "rejected"
    AMBIGUOUS = "ambiguous"


def _fixture_text(value: object, pattern: re.Pattern[str], reason: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError(reason)
    return value


@dataclass(frozen=True, slots=True)
class PublishStep:
    """One reviewed change; dependency repositories can never be targets."""

    repository_key: str
    expected_head: str
    target_head: str

    def __post_init__(self) -> None:
        _fixture_text(self.repository_key, _ALIAS, "fixture_repository_required")
        _fixture_text(self.expected_head, _HEAD, "full_expected_head_required")
        _fixture_text(self.target_head, _HEAD, "full_target_head_required")
        if self.expected_head == self.target_head:
            raise ValueError("target_head_must_change")


@dataclass(frozen=True, slots=True)
class PublishPlan:
    """Immutable, ordered, provider-neutral plan with authority permanently disabled."""

    reviewed: ReviewedTopology
    steps: tuple[PublishStep, ...]
    policy: PublishPolicy = PublishPolicy.HUMAN_REVIEW_ONLY

    def __post_init__(self) -> None:
        _validate_fixture_topology(self.reviewed)
        if (
            not isinstance(self.steps, tuple)
            or not 1 <= len(self.steps) <= _MAX_STEPS
            or any(not isinstance(step, PublishStep) for step in self.steps)
        ):
            raise ValueError("invalid_immutable_publish_steps")
        if not isinstance(self.policy, PublishPolicy):
            raise TypeError("invalid_publish_policy")
        by_key = {pin.key: pin for pin in self.reviewed.repositories}
        seen: set[tuple[str, str, str]] = set()
        previous_head = None
        for step in self.steps:
            pin = by_key.get(step.repository_key)
            if pin is None:
                raise ValueError("unreviewed_publish_target")
            if pin.role is not RepositoryRole.PRIMARY:
                raise ValueError("dependency_publish_forbidden")
            identity = (step.repository_key, step.expected_head, step.target_head)
            if identity in seen:
                raise ValueError("duplicate_publish_target")
            if previous_head is None and step.expected_head != pin.head:
                raise ValueError("reviewed_head_mismatch")
            if previous_head is not None and step.expected_head != previous_head:
                raise ValueError("publish_chain_mismatch")
            seen.add(identity)
            previous_head = step.target_head

    @property
    def publish_authorized(self) -> bool:
        return False

    @property
    def lock_order(self) -> tuple[str, ...]:
        """Return a stable lexical lock order for future multi-target adapters."""
        return tuple(sorted({step.repository_key for step in self.steps}))

    def observed_matches(self, observed: ReviewedTopology) -> bool:
        try:
            self.reviewed.plan_reads(observed)
        except TopologyDrift:
            return False
        return True


def _validate_fixture_topology(topology: ReviewedTopology) -> None:
    if (
        not isinstance(topology, ReviewedTopology)
        or not _ALIAS.fullmatch(topology.project)
        or not _ALIAS.fullmatch(topology.revision)
        or len(topology.repositories) > _MAX_STEPS
        or any(
            not _ALIAS.fullmatch(pin.key)
            or not pin.ref.startswith("refs/fixture/")
            for pin in topology.repositories
        )
    ):
        raise ValueError("fixture_topology_required")


@dataclass(frozen=True, slots=True)
class PublishEvent:
    """A recorded observation, never an instruction to contact a provider."""

    action: PublishAction
    observed: ReviewedTopology
    step: int | None = None
    outcome: CommitOutcome | None = None
    head: str | None = None

    def __post_init__(self) -> None:
        _validate_fixture_topology(self.observed)
        if not isinstance(self.action, PublishAction):
            raise TypeError("invalid_publish_action")
        if self.head is not None:
            _fixture_text(self.head, _HEAD, "invalid_observed_head")
        if self.action is PublishAction.ROLLBACK:
            if self.step is not None or self.outcome is not None:
                raise ValueError("invalid_rollback_event")
            if self.head is None:
                raise ValueError("rollback_requires_observed_head")
        else:
            if type(self.step) is not int or not 1 <= self.step <= _MAX_STEPS:
                raise ValueError("invalid_publish_step")
            if self.action is PublishAction.COMMIT:
                if not isinstance(self.outcome, CommitOutcome) or self.head is not None:
                    raise ValueError("invalid_commit_event")
            elif self.outcome is not None:
                raise ValueError("reconcile_has_no_commit_outcome")
            elif self.head is None:
                raise ValueError("reconcile_requires_observed_head")


@dataclass(frozen=True, slots=True)
class PublishTransition:
    index: int
    action: str
    phase: PublishPhase
    reason: str
    committed_steps: int

    def safe_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "action": self.action,
            "phase": self.phase.value,
            "reason": self.reason,
            "committed_steps": self.committed_steps,
        }


@dataclass(frozen=True, slots=True)
class PublishReport:
    phase: PublishPhase
    committed_steps: int
    retries: int
    unresolved_change: bool
    rolled_back_steps: int
    transitions: tuple[PublishTransition, ...]
    policy: PublishPolicy
    lock_order: tuple[str, ...]

    def safe_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "evidence_class": "synthetic-only",
            "phase": self.phase.value,
            "committed_steps": self.committed_steps,
            "retries": self.retries,
            "unresolved_change": self.unresolved_change,
            "rolled_back_steps": self.rolled_back_steps,
            "policy": self.policy.value,
            "lock_order": list(self.lock_order),
            "publish_authorized": False,
            "external_effects": False,
            "network_used": False,
            "provider_invoked": False,
            "recovery_needed": self.unresolved_change
            or self.phase in (PublishPhase.UNKNOWN, PublishPhase.RECONCILING),
            "transitions": [row.safe_dict() for row in self.transitions],
        }


@dataclass(frozen=True, slots=True)
class _State:
    phase: PublishPhase = PublishPhase.PREPARED
    committed: int = 0
    attempts: int = 0
    retries: int = 0
    unresolved: bool = False
    rolled_back: int = 0


def _advance(plan: PublishPlan, state: _State) -> _State:
    committed = state.committed + 1
    phase = (
        PublishPhase.SUCCEEDED
        if committed == len(plan.steps)
        else PublishPhase.PARTIAL
    )
    return replace(state, phase=phase, committed=committed, attempts=0, unresolved=False)


def _rejected(state: _State) -> _State:
    if state.attempts < 2:
        return replace(state, phase=PublishPhase.RETRYABLE, unresolved=False)
    return replace(state, phase=PublishPhase.HOLD, unresolved=False)


def _apply_event(plan: PublishPlan, state: _State, event: PublishEvent) -> tuple[_State, str]:
    if state.phase is PublishPhase.BLOCKED:
        return state, "blocked_no_change"
    if state.phase in (
        PublishPhase.SUCCEEDED,
        PublishPhase.ROLLED_BACK,
        PublishPhase.HOLD,
    ):
        return state, "terminal_no_change"

    try:
        plan.reviewed.plan_reads(event.observed)
    except TopologyDrift:
        return replace(state, phase=PublishPhase.BLOCKED), "reviewed_pins_drift"

    if state.unresolved:
        if event.action is not PublishAction.RECONCILE or event.step != state.committed + 1:
            return state, "reconciliation_required"
        if event.head == plan.steps[state.committed].target_head:
            return _advance(plan, state), "reconciled_as_applied"
        if event.head == plan.steps[state.committed].expected_head:
            return _rejected(state), "reconciled_as_not_applied"
        return replace(state, phase=PublishPhase.RECONCILING), "unrelated_head"

    if event.action is PublishAction.ROLLBACK:
        if state.committed == 0:
            return state, "nothing_to_roll_back"
        expected = plan.steps[state.committed - 1].target_head
        if event.head != expected:
            return replace(state, phase=PublishPhase.RECONCILING), "rollback_head_mismatch"
        return replace(
            state,
            phase=PublishPhase.ROLLED_BACK,
            committed=0,
            rolled_back=state.committed,
        ), "simulated_rollback"

    if event.action is not PublishAction.COMMIT:
        return state, "nothing_to_reconcile"
    if event.step != state.committed + 1:
        return state, "unexpected_step"

    attempted = replace(
        state,
        attempts=state.attempts + 1,
        retries=state.retries + int(state.attempts > 0),
    )
    if event.outcome is CommitOutcome.AMBIGUOUS:
        return replace(attempted, phase=PublishPhase.UNKNOWN, unresolved=True), "ambiguous_commit"
    if event.outcome is CommitOutcome.APPLIED:
        return _advance(plan, attempted), "simulated_commit"
    return _rejected(attempted), "simulated_rejection"


def simulate(
    plan: PublishPlan,
    observed: ReviewedTopology,
    events: tuple[PublishEvent, ...],
) -> PublishReport:
    """Apply bounded recorded events; never infer or execute external side effects."""
    if not isinstance(plan, PublishPlan):
        raise TypeError("publish_plan_required")
    _validate_fixture_topology(observed)
    if (
        not isinstance(events, tuple)
        or len(events) > _MAX_EVENTS
        or any(not isinstance(event, PublishEvent) for event in events)
    ):
        raise ValueError("invalid_immutable_publish_events")

    if plan.observed_matches(observed):
        state = _State()
        reason = "reviewed_pins_match"
    else:
        state = _State(phase=PublishPhase.BLOCKED)
        reason = "reviewed_pins_drift"
    history = [PublishTransition(0, "prepare", state.phase, reason, 0)]
    for index, event in enumerate(events, start=1):
        state, reason = _apply_event(plan, state, event)
        history.append(
            PublishTransition(index, event.action.value, state.phase, reason, state.committed)
        )
    return PublishReport(
        phase=state.phase,
        committed_steps=state.committed,
        retries=state.retries,
        unresolved_change=state.unresolved,
        rolled_back_steps=state.rolled_back,
        transitions=tuple(history),
        policy=plan.policy,
        lock_order=plan.lock_order,
    )


def _fixture_plan() -> tuple[PublishPlan, ReviewedTopology]:
    primary = RepositoryPin(
        "fixture-app", RepositoryRole.PRIMARY, "refs/fixture/app", "a" * 40
    )
    dependency = RepositoryPin(
        "fixture-lib", RepositoryRole.DEPENDENCY, "refs/fixture/lib", "b" * 40
    )
    topology = ReviewedTopology("fixture-project", "fixture-v1", (primary, dependency))
    plan = PublishPlan(
        topology,
        (
            PublishStep(primary.key, primary.head, "c" * 40),
            PublishStep(primary.key, "c" * 40, "d" * 40),
        ),
    )
    return plan, topology


def main() -> int:
    """Print safe scenarios with no input paths, credentials, or SCM commands."""
    if sys.argv[1:]:
        print('{"status": "invalid_arguments"}')
        return 2
    plan, topology = _fixture_plan()
    first = PublishEvent(PublishAction.COMMIT, topology, 1, CommitOutcome.APPLIED)
    second = PublishEvent(PublishAction.COMMIT, topology, 2, CommitOutcome.APPLIED)
    ambiguous = PublishEvent(PublishAction.COMMIT, topology, 2, CommitOutcome.AMBIGUOUS)
    reconciled = PublishEvent(
        PublishAction.RECONCILE, topology, 2, head=plan.steps[1].target_head
    )
    rollback = PublishEvent(PublishAction.ROLLBACK, topology, head=plan.steps[0].target_head)
    drift = replace(topology, repositories=(topology.repositories[0], replace(
        topology.repositories[1], head="e" * 40
    )))
    reports = {
        "success": simulate(plan, topology, (first, second)),
        "unknown": simulate(plan, topology, (first, ambiguous, reconciled)),
        "rollback": simulate(plan, topology, (first, rollback)),
        "drift": simulate(plan, drift, (first, second)),
    }
    print(json.dumps({name: report.safe_dict() for name, report in reports.items()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
