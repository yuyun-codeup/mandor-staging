"""Tests for the provider-neutral policy gate."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mandor.policy_gate import (
    Action,
    CheckEvidence,
    GateStatus,
    Policy,
    PolicyError,
    PolicyEvaluator,
    PolicyLedger,
    Reason,
    RetryController,
    ReviewEvidence,
    demo_request,
)


def _open_policy() -> Policy:
    return Policy(
        "fixture-project",
        "fixture-repository",
        Action.PUBLISH.value,
        mode="optional_dry_run",
        emergency_brake=False,
        max_retries=2,
    )


def test_default_policy_is_human_review_only_and_braked() -> None:
    decision = PolicyEvaluator().evaluate(demo_request())
    assert decision.status is GateStatus.HOLD
    assert decision.reason is Reason.EMERGENCY_BRAKE
    assert not decision.publish_authorized


def test_dry_run_requires_independent_owner_approval() -> None:
    request = replace(demo_request(), policy=_open_policy(), approval=None)
    decision = PolicyEvaluator().evaluate(request)
    assert decision.status is GateStatus.APPROVAL_REQUIRED
    assert decision.reason is Reason.APPROVAL_MISSING


def test_approved_dry_run_never_authorizes_external_publish() -> None:
    decision = PolicyEvaluator().evaluate(replace(demo_request(approved=True), policy=_open_policy()))
    assert decision.status is GateStatus.SIMULATED
    assert decision.reason is Reason.SIMULATION_APPROVED
    assert decision.merge_authorized is False
    assert decision.publish_authorized is False


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("observed_head", Reason.REVIEWED_HEAD_DRIFT),
        ("observed_target", Reason.TARGET_DRIFT),
    ],
)
def test_reviewed_pin_and_target_drift_hold(field: str, reason: Reason) -> None:
    request = replace(demo_request(), policy=_open_policy())
    changed = replace(request, **{field: "c" * 40})
    assert PolicyEvaluator().evaluate(changed).reason is reason


def test_reviewer_must_be_independent_and_capabilities_complete() -> None:
    request = replace(
        demo_request(approved=True),
        policy=_open_policy(),
        review=ReviewEvidence("worker-one", "worker-one"),
        capabilities=frozenset({"reviewed_head_pin"}),
    )
    assert PolicyEvaluator().evaluate(request).reason is Reason.REVIEWER_NOT_INDEPENDENT


def test_future_or_expired_check_is_rejected() -> None:
    request = replace(
        demo_request(approved=True),
        policy=_open_policy(),
        checks=(
            CheckEvidence(
                "a" * 40,
                "123",
                True,
                "2026-12-24T00:11:00Z",
                "2026-12-24T00:30:00Z",
            ),
        ),
    )
    assert PolicyEvaluator().evaluate(request).reason is Reason.CHECK_TIME_INVALID


def test_unknown_outcome_reconciles_and_retry_is_bounded() -> None:
    controller = RetryController(2)
    result = controller.reconcile("unknown", 1)
    assert result.state == "RECONCILING"
    assert result.reason is Reason.RECONCILIATION_REQUIRED
    held = controller.reconcile("failed", 3)
    assert held.state == "HOLD"
    assert held.reason is Reason.RETRY_LIMIT


def test_ledger_is_idempotent_and_rejects_payload_conflict(tmp_path: Path) -> None:
    database = tmp_path / "policy.sqlite"
    request = replace(demo_request(approved=True), policy=_open_policy())
    decision = PolicyEvaluator().evaluate(request)
    ledger = PolicyLedger(str(database))
    assert ledger.record(request, decision) == decision
    assert ledger.record(request, decision) == decision
    conflicting = replace(request, observed_head="c" * 40)
    with pytest.raises(PolicyError, match="request_id_payload_conflict"):
        ledger.record(conflicting, decision)
    ledger.close()
    reopened = PolicyLedger(str(database))
    assert reopened.get(request.request_id) == decision
    reopened.close()
