"""Tests for local/fake release governance and incident rehearsal."""

import json
import subprocess
import sys
from dataclasses import replace

import pytest

from mandor.release_governance import (
    CheckName,
    CheckStatus,
    IncidentOutcome,
    IncidentScenario,
    RehearsalEvent,
    RehearsalLedger,
    ReleaseCandidate,
    ReleaseDecision,
    bounded_report,
    evaluate_release,
    redact_report,
    simulate_incident,
)


def test_candidate_defaults_to_hold_and_has_no_authority():
    candidate = ReleaseCandidate(
        "fixture-candidate",
        "a" * 40,
        "fixture-target-main",
    )
    evaluation = evaluate_release(candidate)
    assert evaluation.decision is ReleaseDecision.HOLD
    assert evaluation.publish_authorized is False
    assert evaluation.rollback_authorized is False
    assert {row.name for row in evaluation.checks} >= {
        CheckName.SECRET_SAFETY,
        CheckName.CAPABILITY,
        CheckName.FENCING,
        CheckName.DUPLICATE,
        CheckName.BACKUP_RESTORE,
        CheckName.RETENTION,
        CheckName.AUDIT,
        CheckName.UNKNOWN,
        CheckName.ROLLBACK,
    }
    assert any(row.status is CheckStatus.FAIL for row in evaluation.checks)


def test_ready_fixture_stays_hold_until_explicit_request():
    candidate = ReleaseCandidate.fixture_ready()
    assert evaluate_release(candidate).decision is ReleaseDecision.HOLD
    evaluation = evaluate_release(candidate, request_go=True)
    assert evaluation.decision is ReleaseDecision.GO
    assert evaluation.all_checks_passed
    safe = evaluation.safe_dict()
    assert safe["publish_authorized"] is False
    assert safe["rollback_authorized"] is False
    assert safe["external_effects"] is False


@pytest.mark.parametrize(
    ("field", "value", "reason", "decision"),
    [
        ("secret_material", True, "raw_secret_material_detected", ReleaseDecision.NO_GO),
        ("duplicate_mutation", True, "duplicate_mutation_detected", ReleaseDecision.NO_GO),
        ("unknown_attempts", 1, "unresolved_unknown_attempt", ReleaseDecision.NO_GO),
        ("observed_fencing_token", 6, "fencing_token_missing_or_stale", ReleaseDecision.NO_GO),
        ("observed_head", "b" * 40, "reviewed_head_drift_or_missing", ReleaseDecision.NO_GO),
    ],
)
def test_unsafe_preflight_is_no_go(field, value, reason, decision):
    candidate = replace(ReleaseCandidate.fixture_ready(), **{field: value})
    evaluation = evaluate_release(candidate, request_go=True)
    assert evaluation.decision is decision
    row = next(row for row in evaluation.checks if row.reason == reason)
    assert row.severity == "no_go"


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("backup_verified", "backup_restore_evidence_missing"),
        ("retention_verified", "retention_evidence_missing"),
        ("audit_verified", "audit_evidence_missing"),
        ("rollback_verified", "rollback_evidence_missing"),
        ("owner_approval", "two_person_approval_missing"),
        ("available_capabilities", "required_capability_missing"),
    ],
)
def test_missing_evidence_is_hold(field, reason):
    candidate = replace(ReleaseCandidate.fixture_ready(), **{field: None if field == "owner_approval" else False if field != "available_capabilities" else ()})
    evaluation = evaluate_release(candidate, request_go=True)
    assert evaluation.decision is ReleaseDecision.HOLD
    assert next(row for row in evaluation.checks if row.reason == reason).severity == "hold"


def test_reviewed_head_missing_is_no_go_and_review_is_not_approval():
    candidate = replace(ReleaseCandidate.fixture_ready(), reviewed_head=None)
    evaluation = evaluate_release(candidate, request_go=True)
    assert evaluation.decision is ReleaseDecision.HOLD
    assert next(row for row in evaluation.checks if row.name is CheckName.REVIEWED_HEAD).status is CheckStatus.UNKNOWN


def test_fencing_and_duplicate_are_typed_and_bounded():
    with pytest.raises(ValueError, match="invalid_fencing_token"):
        replace(ReleaseCandidate.fixture_ready(), fencing_token=0)
    with pytest.raises(ValueError, match="invalid_unknown_attempts"):
        replace(ReleaseCandidate.fixture_ready(), unknown_attempts=33)
    with pytest.raises(ValueError, match="invalid_required_capabilities"):
        replace(ReleaseCandidate.fixture_ready(), required_capabilities=("bad value",))


@pytest.mark.parametrize("scenario", list(IncidentScenario))
def test_every_incident_scenario_is_deterministic_and_safe(scenario):
    first = simulate_incident(scenario)
    second = simulate_incident(scenario.value)
    assert first == second
    assert first["evidence_class"] == "synthetic-only"
    assert first["publish_authorized"] is False
    assert first["external_effects"] is False
    assert "payload" not in first
    assert len(json.dumps(first, sort_keys=True)) <= 32_768


def test_incident_idempotency_replay_is_not_duplicate_and_conflict_is_no_go():
    replay = simulate_incident(IncidentScenario.UNKNOWN_ATTEMPT, replay=True)
    assert replay["outcome"] == IncidentOutcome.REPLAYED.value
    assert replay["reason"] == "idempotent_replay"
    assert replay["replayed"] is True
    conflict = simulate_incident(IncidentScenario.UNKNOWN_ATTEMPT, conflict=True)
    assert conflict["outcome"] == IncidentOutcome.CONFLICT.value
    assert conflict["reason"] == "idempotency_conflict"
    assert conflict["release_decision"] == ReleaseDecision.NO_GO.value


def test_ledger_rejects_new_event_after_bound_and_detects_same_key_conflict():
    ledger = RehearsalLedger(_max_events=1)
    first = RehearsalEvent("fixture-event-a", IncidentScenario.UNKNOWN_ATTEMPT, {"x": 1})
    assert ledger.apply(first).outcome is IncidentOutcome.UNRESOLVED
    assert ledger.apply(first).outcome is IncidentOutcome.REPLAYED
    conflict = ledger.apply(
        RehearsalEvent("fixture-event-a", IncidentScenario.UNKNOWN_ATTEMPT, {"x": 2})
    )
    assert conflict.outcome is IncidentOutcome.CONFLICT
    with pytest.raises(ValueError, match="incident_event_limit_exceeded"):
        ledger.apply(RehearsalEvent("fixture-event-b", IncidentScenario.UNKNOWN_ATTEMPT, {"x": 1}))


def test_report_redaction_and_bounding_never_echoes_secret_like_values():
    value = {
        "token": "sk-private-secret",
        "password_value": "private-password",
        "path": "/home/operator/private.sqlite",
        "nested": [{"credential": "raw-secret"}],
    }
    safe = redact_report(value)
    assert safe == {
        "token": "<redacted>",
        "password_value": "<redacted>",
        "path": "<redacted>",
        "nested": [{"credential": "<redacted>"}],
    }
    assert bounded_report({"blob": "x" * 100_000})["report_truncated"] is True


def test_invalid_scenario_and_invalid_arguments_fail_closed():
    invalid = simulate_incident("not-a-scenario")
    assert invalid["release_decision"] == ReleaseDecision.NO_GO.value
    assert invalid["publish_authorized"] is False

    command = [sys.executable, "-m", "mandor.release_governance"]
    run = subprocess.run(command, capture_output=True, check=False, timeout=10)
    assert run.returncode == 0
    assert json.loads(run.stdout)["release"]["decision"] == "HOLD"
    invalid_run = subprocess.run(
        [*command, "--unexpected"], capture_output=True, check=False, timeout=10,
    )
    assert invalid_run.returncode == 2
    assert json.loads(invalid_run.stdout)["release_decision"] == "HOLD"


def test_cli_incident_is_repeatable():
    command = [sys.executable, "-m", "mandor.release_governance", "incident", "rollback_failure"]
    first = subprocess.run(command, capture_output=True, check=False, timeout=10)
    second = subprocess.run(command, capture_output=True, check=False, timeout=10)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    output = json.loads(first.stdout)
    assert output["reason"] == "rollback_not_verified"
