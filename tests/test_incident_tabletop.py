"""Exercise the public incident tabletop and its release/handoff boundaries."""

import json
import subprocess
import sys
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest

from mandor_lab.incident_tabletop import (
    HandoffReceipt,
    Incident,
    IncidentScope,
    Observation,
    RecoveryProof,
    Role,
    evaluate_tabletop,
)
from mandor_lab.release_evidence import FixtureReleaseBinding

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "docs/operations/release-fixture/sample.json"
BUNDLE = SAMPLE.read_bytes()
BINDING = FixtureReleaseBinding(**json.loads(BUNDLE)["binding"])
SCOPE = IncidentScope(BINDING, "fixture-target-local")
INCIDENT = Incident.AMBIGUOUS_ATTEMPT
PROOF = RecoveryProof(SCOPE, INCIDENT, Observation.RUNNER_TERMINAL_VERIFIED)
RECEIPT = HandoffReceipt(SCOPE, INCIDENT, Role.REVIEWER, True)
CLI = [sys.executable, "-m", "mandor_lab.incident_tabletop"]


def _safe(report):
    assert report["release_decision"] == "HOLD"
    assert report["publish_authorized"] is report["rollback_authorized"] is False
    assert report["evidence_class"] == "synthetic-only"
    encoded = json.dumps(report)
    assert all(v not in encoded for v in (
        BINDING.candidate, BINDING.commit_sha, BINDING.run_id, SCOPE.target, "private-note",
    ))
    assert report["fixture_start"] == "2030-01-01T00:00:00Z"
    assert [item["offset_seconds"] for item in report["timeline"]] == [0, 60, 120, 180, 240, 300]
    assert [item["event"] for item in report["timeline"]] == [
        "detect", "contain", "recover", "verify", "request_handoff", "review_handoff",
    ]


def _run(raw=BUNDLE, proof=PROOF, receipt=RECEIPT):
    result = evaluate_tabletop(BytesIO(raw), SCOPE, INCIDENT, proof=proof, receipt=receipt)
    _safe(result)
    return result


def test_verified_and_acknowledged_is_still_hold():
    result = _run()
    assert result["incident_verified"]
    assert result["handoff_acknowledged"]
    assert result["fixture_handoff_owner"] == "reviewer"
    assert result["fixture_recovery_seconds"] == 180
    assert result["blockers"] == ["staging_evidence_and_release_sign_off_required"]


@pytest.mark.parametrize(
    "proof,reason",
    [
        (None, "terminal_evidence_missing"),
        (replace(PROOF, observation=Observation.UNKNOWN), "terminal_evidence_missing"),
        (replace(PROOF, observation=Observation.RESTORE_VERIFIED), "unexpected_incident_observation"),
        (replace(PROOF, incident=Incident.FAILED_RESTORE), "incident_mismatch"),
        (replace(PROOF, scope=replace(SCOPE, target="fixture-target-private-note")), "target_mismatch"),
        (replace(PROOF, scope=replace(SCOPE, binding=replace(BINDING, run_id="9"))),
         "candidate_binding_mismatch"),
    ],
)
def test_wrong_missing_or_unresolved_recovery_never_hands_off(proof, reason):
    result = _run(proof=proof)
    assert not result["incident_verified"] and not result["handoff_acknowledged"]
    assert result["verification_reason"] == reason
    assert result["fixture_recovery_seconds"] is None
    assert result["fixture_handoff_owner"] == "operator"
    assert "unresolved_incident" in result["blockers"]
    assert result["timeline"][-1]["outcome"] == "verification_required"


@pytest.mark.parametrize(
    "receipt,reason",
    [
        (None, "handoff_unacknowledged"),
        (replace(RECEIPT, acknowledged=False), "handoff_unacknowledged"),
        (replace(RECEIPT, role=Role.OPERATOR), "reviewer_required"),
        (replace(RECEIPT, scope=replace(SCOPE, target="fixture-target-private-note")),
         "target_mismatch"),
        (replace(RECEIPT, incident=Incident.FAILED_RESTORE), "incident_mismatch"),
        (replace(RECEIPT, scope=replace(SCOPE, binding=replace(BINDING, commit_sha="c" * 40))),
         "candidate_binding_mismatch"),
    ],
)
def test_incomplete_or_wrongly_scoped_reviewer_handoff_does_not_transfer(receipt, reason):
    result = _run(receipt=receipt)
    assert result["incident_verified"] and not result["handoff_acknowledged"]
    assert result["fixture_handoff_owner"] == "operator"
    assert result["timeline"][-1]["outcome"] == reason


@pytest.mark.parametrize(
    "key,replacement",
    [("candidate", "fixture-private-note"), ("commit_sha", "4" * 40), ("run_id", "9")],
)
def test_release_bundle_internally_valid_but_bound_to_different_candidate(key, replacement):
    data = json.loads(BUNDLE)
    data["binding"][key] = replacement
    for check in data["checks"]:
        check["binding"][key] = replacement
    result = _run(json.dumps(data).encode())
    assert not result["release_fixture_valid"]
    assert result["release_evidence_reason"] == "candidate_binding_mismatch"
    assert result["incident_verified"]
    assert not result["handoff_acknowledged"]
    assert "release_evidence_rejected" in result["blockers"]


def test_missing_or_malformed_bundle_reuses_existing_validation():
    result = _run(b"private-note")
    assert not result["release_fixture_valid"]
    assert result["release_evidence_reason"] == "invalid_json"
    assert result["incident_verified"] and not result["handoff_acknowledged"]


def test_installed_cli_deterministic_with_recovered_held_and_foreign_evidence_cases():
    first = subprocess.run(CLI, input=BUNDLE, capture_output=True, check=False, timeout=10)
    second = subprocess.run(CLI, input=BUNDLE, capture_output=True, check=False, timeout=10)
    assert first.returncode == second.returncode == 0
    assert not first.stderr and not second.stderr
    assert first.stdout == second.stdout
    reports = json.loads(first.stdout)["scenarios"]
    for report in reports.values():
        _safe(report)
    assert reports["ambiguous_open"]["timeline"][0]["outcome"] == "unknown"
    assert reports["restore_open"]["timeline"][0]["outcome"] == "restore_rejected"
    for name in ("ambiguous_open", "restore_open"):
        assert not reports[name]["incident_verified"]
        assert "unresolved_incident" in reports[name]["blockers"]
    for name in ("ambiguous_reconciled", "restore_recovered"):
        assert reports[name]["incident_verified"]
        assert reports[name]["handoff_acknowledged"]
    assert reports["mismatched_target"]["verification_reason"] == "target_mismatch"
    assert reports["mismatched_candidate"]["verification_reason"] == "candidate_binding_mismatch"


def test_cli_malformed_bundle_and_unexpected_args_hold_without_leaks():
    malformed = subprocess.run(
        CLI, input=b"private-note", capture_output=True, check=False, timeout=10,
    )
    assert malformed.returncode == 1 and not malformed.stderr
    for report in json.loads(malformed.stdout)["scenarios"].values():
        _safe(report)
        assert report["release_evidence_reason"] == "invalid_json"
        assert not report["handoff_acknowledged"]
    invalid = subprocess.run(
        [*CLI, "private-note"], input=BUNDLE, capture_output=True, check=False, timeout=10,
    )
    assert invalid.returncode == 2 and not invalid.stderr
    assert json.loads(invalid.stdout) == {
        "error": "invalid_arguments",
        "release_decision": "HOLD",
        "publish_authorized": False,
        "rollback_authorized": False,
    }
