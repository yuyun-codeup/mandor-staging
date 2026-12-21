"""Exercise the immutable fixture simulator, its contracts, and the installed CLI."""

import json
import subprocess
import sys
from dataclasses import FrozenInstanceError, replace

import pytest

from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology
from mandor_lab.topology_rehearsal import (
    Action,
    FixtureEvent,
    FixturePlan,
    FixtureStep,
    Outcome,
    Phase,
    simulate,
)

PRIMARY = RepositoryPin("fixture-app", RepositoryRole.PRIMARY, "refs/fixture/app", "a" * 40)
DEP = RepositoryPin("fixture-lib", RepositoryRole.DEPENDENCY, "refs/fixture/lib", "b" * 40)
TOPOLOGY = ReviewedTopology("fixture-project", "fixture-r1", (PRIMARY, DEP))
HEADS = ("fixture-marker-start", "fixture-marker-first", "fixture-marker-second")
PLAN = FixturePlan(TOPOLOGY, HEADS[0], tuple(FixtureStep(PRIMARY.key, x) for x in HEADS[1:]))
FIRST = FixtureEvent(Action.ADVANCE, TOPOLOGY, step=1, outcome=Outcome.APPLIED)
SECOND = replace(FIRST, step=2)
FAILED = replace(SECOND, outcome=Outcome.REJECTED)
UNKNOWN = replace(SECOND, outcome=Outcome.AMBIGUOUS)


def _reconcile(marker=None, step=2):
    return FixtureEvent(Action.RECONCILE, TOPOLOGY, step=step, marker=marker)


def _rollback(marker=None):
    return FixtureEvent(Action.ROLLBACK, TOPOLOGY, marker=marker)


def _run(*events):
    return simulate(PLAN, TOPOLOGY, events)


def test_dependency_is_read_only_and_unknown_targets_are_never_planned():
    cases = [(DEP.key, "dependency_read_only"), ("fixture-other", "unreviewed_target")]
    for target, reason in cases:
        with pytest.raises(ValueError, match=reason):
            replace(PLAN, steps=(FixtureStep(target, HEADS[1]),))
    report = _run(FIRST, SECOND)
    assert report.phase is Phase.SUCCEEDED
    assert report.applied == 2
    assert DEP.role is RepositoryRole.DEPENDENCY
    assert TOPOLOGY.repositories == (PRIMARY, DEP)


@pytest.mark.parametrize(
    "observed",
    [
        replace(TOPOLOGY, project="fixture-other"),
        replace(TOPOLOGY, revision="fixture-r2"),
        replace(TOPOLOGY, repositories=(PRIMARY,)),
        replace(TOPOLOGY, repositories=(replace(PRIMARY, head="c" * 40), DEP)),
        replace(TOPOLOGY, repositories=(PRIMARY, replace(DEP, head="c" * 40))),
        replace(TOPOLOGY, repositories=(PRIMARY, replace(DEP, ref="refs/fixture/moved"))),
        replace(TOPOLOGY, repositories=(replace(PRIMARY, role=DEP.role),
                                        replace(DEP, role=PRIMARY.role))),
    ],
)
def test_drift_blocks_prepare_and_never_executes_even_a_scripted_success(observed):
    report = simulate(PLAN, observed, (FIRST, SECOND))
    assert report.phase is Phase.BLOCKED
    assert report.applied == 0
    assert [t.reason for t in report.transitions] == [
        "reviewed_pins_drift", "blocked_no_change", "blocked_no_change",
    ]


def test_midrun_drift_blocks_retries_rollback_and_preserves_uncertainty():
    drift = replace(TOPOLOGY, repositories=(PRIMARY, replace(DEP, head="c" * 40)))
    attempted_reconcile = replace(_reconcile(HEADS[2]), observed=drift)
    report = _run(FIRST, UNKNOWN, attempted_reconcile, _rollback(HEADS[1]))
    assert report.phase is Phase.BLOCKED
    assert report.applied == 1
    assert report.retries == 0
    assert report.rolled_back == 0
    assert report.unresolved
    assert report.safe_dict()["recovery_needed"]
    assert report.transitions[-2].reason == "reviewed_pins_drift"
    assert report.transitions[-1].reason == "blocked_no_change"


def test_partial_unknown_and_reconciliation_are_distinct():
    assert _run(FIRST).phase is Phase.PARTIAL
    report = _run(
        FIRST, UNKNOWN, SECOND, _rollback(HEADS[1]), _reconcile(),
        _reconcile("fixture-marker-unrelated"), _reconcile(HEADS[2], step=1),
    )
    assert report.phase is Phase.UNKNOWN
    assert report.unresolved and report.applied == 1
    assert report.retries == 0 and report.rolled_back == 0
    assert [t.reason for t in report.transitions[2:]] == [
        "simulated_ambiguous", "reconciliation_required", "reconciliation_required",
        "evidence_unavailable", "unrelated_marker", "reconciliation_required",
    ]
    confirmed = _run(FIRST, UNKNOWN, _reconcile(HEADS[2]), SECOND)
    assert confirmed.phase is Phase.SUCCEEDED
    assert confirmed.applied == 2 and not confirmed.unresolved
    assert confirmed.retries == 0
    assert confirmed.transitions[-2].reason == "reconciled_as_applied"
    assert confirmed.transitions[-1].reason == "terminal_no_change"


def test_retry_requires_known_rejection_or_prior_marker_and_is_bounded():
    assert _run(FIRST, FAILED).phase is Phase.RETRYABLE
    assert _run(FIRST, UNKNOWN, _reconcile(HEADS[1])).phase is Phase.RETRYABLE
    success = _run(FIRST, UNKNOWN, _reconcile(HEADS[1]), SECOND)
    assert success.phase is Phase.SUCCEEDED
    assert success.retries == 1
    exhausted = _run(FIRST, FAILED, FAILED, SECOND)
    assert exhausted.phase is Phase.RECOVERY_REQUIRED
    assert exhausted.retries == 1 and exhausted.applied == 1
    assert exhausted.transitions[-1].reason == "recovery_required"
    failed_first = replace(FAILED, step=1)
    no_changes = _run(failed_first, failed_first, FIRST)
    assert no_changes.phase is Phase.FAILED
    assert no_changes.applied == 0 and no_changes.retries == 1


def test_out_of_order_duplicate_and_evidence_bound_rollback():
    report = _run(
        SECOND, FIRST, FIRST, FAILED, FAILED,
        _rollback(HEADS[0]), _rollback(HEADS[1]), SECOND,
    )
    assert report.phase is Phase.ROLLED_BACK and report.applied == 0
    assert report.rolled_back == 1
    assert [r.reason for r in report.transitions] == [
        "reviewed_pins_match", "unexpected_step", "simulated_applied", "unexpected_step",
        "simulated_rejected", "simulated_rejected", "rollback_marker_mismatch",
        "simulated_rollback", "terminal_no_change",
    ]
    assert _run(_rollback(HEADS[0])).transitions[-1].reason == "nothing_to_roll_back"


def test_immutable_typed_input_and_report_are_enforced():
    shuffled = replace(TOPOLOGY, repositories=(DEP, PRIMARY))
    first = replace(FIRST, observed=shuffled)
    assert simulate(PLAN, shuffled, (first, SECOND)) == _run(FIRST, SECOND)
    with pytest.raises(ValueError, match="invalid_immutable_events"):
        simulate(PLAN, TOPOLOGY, [FIRST])
    with pytest.raises(ValueError, match="invalid_immutable_events"):
        simulate(PLAN, TOPOLOGY, (FIRST,) * 33)
    with pytest.raises(ValueError, match="invalid_immutable_steps"):
        replace(PLAN, steps=list(PLAN.steps))
    with pytest.raises(ValueError, match="duplicate_fixture_marker"):
        replace(PLAN, steps=(FixtureStep(PRIMARY.key, HEADS[0]),))
    with pytest.raises(ValueError, match="dummy_topology_required"):
        simulate(PLAN, replace(TOPOLOGY, project="private-project"), (FIRST,))
    with pytest.raises(ValueError, match="invalid_advance_evidence"):
        replace(FIRST, outcome="applied")
    with pytest.raises(ValueError, match="invalid_observed_marker"):
        _reconcile("refs/heads/main")
    with pytest.raises(FrozenInstanceError):
        FIRST.step = 2
    report = _run(FIRST, SECOND)
    with pytest.raises(FrozenInstanceError):
        report.applied = 0
    assert not report.safe_dict()["external_effects"]
    assert not report.safe_dict()["cross_repository_atomic"]
    assert TOPOLOGY.repositories == (PRIMARY, DEP)


def test_installed_cli_rehearsal_is_repeatable_and_has_no_io_inputs():
    cmd = [sys.executable, "-m", "mandor_lab.topology_rehearsal"]
    once = subprocess.run(cmd, capture_output=True, check=False, timeout=10)
    twice = subprocess.run(cmd, capture_output=True, check=False, timeout=10)
    assert once.returncode == twice.returncode == 0
    assert not once.stderr and not twice.stderr
    assert once.stdout == twice.stdout
    reports = json.loads(once.stdout)
    assert {k: v["phase"] for k, v in reports.items()} == {
        "success": "succeeded",
        "partial": "partial",
        "unknown": "unknown",
        "retry": "succeeded",
        "reconciliation": "succeeded",
        "rollback": "rolled_back",
        "drift": "blocked",
    }
    assert reports["retry"]["retries"] == 1
    assert reports["unknown"]["unresolved_change"]
    assert reports["rollback"]["rolled_back_steps"] == 1
    assert b"fixture-marker" not in once.stdout
    assert b"refs/fixture/" not in once.stdout
    invalid = subprocess.run(
        [*cmd, "not-an-input-path"], capture_output=True, check=False, timeout=10
    )
    assert invalid.returncode == 2 and not invalid.stderr
    assert json.loads(invalid.stdout) == {"status": "invalid_arguments"}
