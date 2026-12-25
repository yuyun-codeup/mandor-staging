"""Tests for the provider-neutral atomic publish plan and recovery simulator."""

from dataclasses import FrozenInstanceError, replace

import pytest

from mandor.atomic_publish import (
    CommitOutcome,
    PublishAction,
    PublishEvent,
    PublishPhase,
    PublishPlan,
    PublishStep,
    simulate,
)
from mandor.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology

PRIMARY = RepositoryPin(
    "fixture-app", RepositoryRole.PRIMARY, "refs/fixture/app", "a" * 40
)
DEPENDENCY = RepositoryPin(
    "fixture-lib", RepositoryRole.DEPENDENCY, "refs/fixture/lib", "b" * 40
)
TOPOLOGY = ReviewedTopology("fixture-project", "fixture-v1", (PRIMARY, DEPENDENCY))
PLAN = PublishPlan(
    TOPOLOGY,
    (
        PublishStep(PRIMARY.key, PRIMARY.head, "c" * 40),
        PublishStep(PRIMARY.key, "c" * 40, "d" * 40),
    ),
)
FIRST = PublishEvent(PublishAction.COMMIT, TOPOLOGY, 1, CommitOutcome.APPLIED)
SECOND = PublishEvent(PublishAction.COMMIT, TOPOLOGY, 2, CommitOutcome.APPLIED)


def _commit(step: int, outcome: CommitOutcome) -> PublishEvent:
    return PublishEvent(PublishAction.COMMIT, TOPOLOGY, step, outcome)


def _reconcile(step: int, head: str) -> PublishEvent:
    return PublishEvent(PublishAction.RECONCILE, TOPOLOGY, step, head=head)


def _rollback(head: str) -> PublishEvent:
    return PublishEvent(PublishAction.ROLLBACK, TOPOLOGY, head=head)


def test_plan_requires_reviewed_primary_and_keeps_dependencies_read_only():
    with pytest.raises(ValueError, match="dependency_publish_forbidden"):
        PublishPlan(
            TOPOLOGY,
            (PublishStep(DEPENDENCY.key, DEPENDENCY.head, "c" * 40),),
        )

    with pytest.raises(ValueError, match="duplicate_publish_target"):
        PublishPlan(
            TOPOLOGY,
            (
                PublishStep(PRIMARY.key, PRIMARY.head, "c" * 40),
                PublishStep(PRIMARY.key, PRIMARY.head, "c" * 40),
            ),
        )

    assert PLAN.publish_authorized is False
    assert PLAN.lock_order == ("fixture-app",)
    assert PLAN.steps[0].repository_key == "fixture-app"


def test_success_requires_ordered_steps_and_never_authorizes_publish():
    report = simulate(PLAN, TOPOLOGY, (FIRST, SECOND))
    assert report.phase is PublishPhase.SUCCEEDED
    assert report.committed_steps == 2
    assert report.retries == 0
    safe = report.safe_dict()
    assert safe["publish_authorized"] is False
    assert safe["external_effects"] is False
    assert safe["provider_invoked"] is False
    assert safe["lock_order"] == ["fixture-app"]

    out_of_order = simulate(PLAN, TOPOLOGY, (SECOND, FIRST))
    assert out_of_order.phase is PublishPhase.PARTIAL
    assert out_of_order.committed_steps == 1
    assert out_of_order.transitions[1].reason == "unexpected_step"


def test_unknown_requires_reconcile_and_reconcile_can_finish():
    report = simulate(
        PLAN,
        TOPOLOGY,
        (FIRST, _commit(2, CommitOutcome.AMBIGUOUS), _reconcile(2, "d" * 40)),
    )
    assert report.phase is PublishPhase.SUCCEEDED
    assert report.committed_steps == 2
    assert not report.unresolved_change
    assert report.transitions[-2].reason == "ambiguous_commit"
    assert report.transitions[-1].reason == "reconciled_as_applied"


def test_reconcile_rejects_unrelated_head_and_never_blind_retries():
    report = simulate(
        PLAN,
        TOPOLOGY,
        (FIRST, _commit(2, CommitOutcome.AMBIGUOUS), _reconcile(2, "e" * 40)),
    )
    assert report.phase is PublishPhase.RECONCILING
    assert report.unresolved_change
    assert report.safe_dict()["recovery_needed"] is True


def test_rollback_requires_observed_target_head():
    report = simulate(PLAN, TOPOLOGY, (FIRST, _rollback("e" * 40)))
    assert report.phase is PublishPhase.RECONCILING
    assert report.committed_steps == 1

    report = simulate(PLAN, TOPOLOGY, (FIRST, _rollback("c" * 40)))
    assert report.phase is PublishPhase.ROLLED_BACK
    assert report.committed_steps == 0
    assert report.rolled_back_steps == 1


@pytest.mark.parametrize(
    "observed",
    [
        replace(TOPOLOGY, project="fixture-other"),
        replace(TOPOLOGY, revision="fixture-v2"),
        replace(TOPOLOGY, repositories=(PRIMARY,)),
        replace(TOPOLOGY, repositories=(PRIMARY, replace(DEPENDENCY, head="e" * 40))),
        replace(
            TOPOLOGY,
            repositories=(replace(PRIMARY, head="e" * 40), DEPENDENCY),
        ),
    ],
)
def test_reviewed_pin_drift_blocks_every_event(observed):
    report = simulate(PLAN, observed, (FIRST, SECOND))
    assert report.phase is PublishPhase.BLOCKED
    assert report.committed_steps == 0
    assert [row.reason for row in report.transitions] == [
        "reviewed_pins_drift",
        "blocked_no_change",
        "blocked_no_change",
    ]


def test_events_and_reports_are_immutable_and_bounded():
    with pytest.raises(ValueError, match="invalid_immutable_publish_events"):
        simulate(PLAN, TOPOLOGY, [FIRST])

    with pytest.raises(ValueError, match="invalid_immutable_publish_events"):
        simulate(PLAN, TOPOLOGY, (FIRST,) * 33)

    report = simulate(PLAN, TOPOLOGY, (FIRST, SECOND))
    with pytest.raises(FrozenInstanceError):
        report.committed_steps = 0

    with pytest.raises(ValueError, match="invalid_rollback_event"):
        PublishEvent(PublishAction.ROLLBACK, TOPOLOGY, step=1, head="c" * 40)

    with pytest.raises(ValueError, match="rollback_requires_observed_head"):
        PublishEvent(PublishAction.ROLLBACK, TOPOLOGY)


def test_installed_cli_is_repeatable_and_safe():
    import json
    import subprocess
    import sys

    command = [sys.executable, "-m", "mandor.atomic_publish"]
    first = subprocess.run(command, capture_output=True, check=False, timeout=10)
    second = subprocess.run(command, capture_output=True, check=False, timeout=10)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    assert not first.stderr
    data = json.loads(first.stdout)
    assert data["success"]["phase"] == "succeeded"
    assert data["unknown"]["phase"] == "succeeded"
    assert data["rollback"]["phase"] == "rolled_back"
    assert data["drift"]["phase"] == "blocked"
    assert all(row["publish_authorized"] is False for row in data.values())
    assert b"fixture-marker" not in first.stdout
    assert b"refs/fixture/" not in first.stdout
