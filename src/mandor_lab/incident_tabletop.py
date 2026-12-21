"""Release-operator tabletop for two disposable, non-authoritative incident fixtures."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import BinaryIO

from mandor_lab.release_evidence import FixtureReleaseBinding, evaluate
from mandor_lab.runners.pilot import run_pilot
from mandor_lab.storage.project_restore import (
    export_fixture_graph,
    fixture_graph_source,
    restore_fixture_graph,
)
from mandor_lab.storage.project_restore_plan import RestorePlanError

_TARGET = re.compile(r"fixture-target-[a-z0-9][a-z0-9-]{0,39}")
_START = "2030-01-01T00:00:00Z"


class Incident(StrEnum):
    AMBIGUOUS_ATTEMPT = "ambiguous_attempt"
    FAILED_RESTORE = "failed_restore"


class Observation(StrEnum):
    UNKNOWN = "unknown"
    RUNNER_TERMINAL_VERIFIED = "runner_terminal_verified"
    RESTORE_REJECTED = "restore_rejected"
    RESTORE_VERIFIED = "restore_verified"


class Role(StrEnum):
    OPERATOR = "operator"
    REVIEWER = "reviewer"


_EXPECTED = {
    Incident.AMBIGUOUS_ATTEMPT: (
        Observation.UNKNOWN, Observation.RUNNER_TERMINAL_VERIFIED, "terminal_evidence_missing",
    ),
    Incident.FAILED_RESTORE: (
        Observation.RESTORE_REJECTED, Observation.RESTORE_VERIFIED, "restore_not_verified",
    ),
}


@dataclass(frozen=True, slots=True)
class IncidentScope:
    binding: FixtureReleaseBinding
    target: str

    def __post_init__(self) -> None:
        if not isinstance(self.binding, FixtureReleaseBinding):
            raise TypeError("expected_fixture_binding")
        if not isinstance(self.target, str) or not _TARGET.fullmatch(self.target):
            raise ValueError("invalid_fixture_target")


@dataclass(frozen=True, slots=True)
class RecoveryProof:
    scope: IncidentScope
    incident: Incident
    observation: Observation

    def __post_init__(self) -> None:
        if (
            not isinstance(self.scope, IncidentScope)
            or not isinstance(self.incident, Incident)
            or not isinstance(self.observation, Observation)
        ):
            raise TypeError("invalid_recovery_proof")


@dataclass(frozen=True, slots=True)
class HandoffReceipt:
    scope: IncidentScope
    incident: Incident
    role: Role
    acknowledged: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.scope, IncidentScope)
            or not isinstance(self.incident, Incident)
            or not isinstance(self.role, Role)
            or not isinstance(self.acknowledged, bool)
        ):
            raise TypeError("invalid_handoff_receipt")


def _mismatch(expected: IncidentScope, recorded: IncidentScope) -> str | None:
    if recorded.binding != expected.binding:
        return "candidate_binding_mismatch"
    if recorded.target != expected.target:
        return "target_mismatch"
    return None


def _verify(scope: IncidentScope, incident: Incident, proof: RecoveryProof | None) -> str | None:
    fault, success, pending = _EXPECTED[incident]
    if proof is None:
        return pending
    mismatch = _mismatch(scope, proof.scope)
    if mismatch:
        return mismatch
    if proof.incident is not incident:
        return "incident_mismatch"
    if proof.observation is success:
        return None
    return pending if proof.observation is fault else "unexpected_incident_observation"


def _review(
    scope: IncidentScope, incident: Incident, receipt: HandoffReceipt | None,
    *, eligible: bool,
) -> str | None:
    if receipt is None:
        return "handoff_unacknowledged"
    mismatch = _mismatch(scope, receipt.scope)
    if mismatch:
        return mismatch
    if receipt.incident is not incident:
        return "incident_mismatch"
    if receipt.role is not Role.REVIEWER:
        return "reviewer_required"
    if not receipt.acknowledged:
        return "handoff_unacknowledged"
    if not eligible:
        return "verification_required"
    return None


def _row(offset: int, role: Role, event: str, outcome: str) -> dict:
    return {"offset_seconds": offset, "role": role.value, "event": event, "outcome": outcome}


def _report(
    scope: IncidentScope,
    incident: Incident,
    ci: dict[str, object],
    proof: RecoveryProof | None,
    receipt: HandoffReceipt | None,
) -> dict:
    reason = _verify(scope, incident, proof)
    verified = reason is None
    package_valid = ci["fixture_valid"] is True
    review = _review(scope, incident, receipt, eligible=verified and package_valid)
    timeline = [
        _row(0, Role.OPERATOR, "detect", _EXPECTED[incident][0].value),
        _row(60, Role.OPERATOR, "contain", "simulate_freeze_new_claims"),
        _row(120, Role.OPERATOR, "recover", "reconcile_without_relaunch"
             if incident is Incident.AMBIGUOUS_ATTEMPT else "restore_to_isolated_fixture"),
        _row(180, Role.OPERATOR, "verify", reason or _EXPECTED[incident][1].value),
        _row(240, Role.OPERATOR, "request_handoff", "review_requested"),
        _row(300, Role.REVIEWER, "review_handoff", review or "fixture_handoff_acknowledged"),
    ]
    blockers = ["staging_evidence_and_release_sign_off_required"]
    if not verified:
        blockers.append("unresolved_incident")
    if not package_valid:
        blockers.append("release_evidence_rejected")
    if review:
        blockers.append("handoff_pending")
    return {
        "schema_version": 1,
        "evidence_class": "synthetic-only",
        "incident": incident.value,
        "fixture_start": _START,
        "timeline": timeline,
        "fixture_recovery_seconds": 180 if verified else None,
        "incident_verified": verified,
        "verification_reason": reason,
        "release_fixture_valid": package_valid,
        "release_evidence_reason": ci["reason"],
        "handoff_acknowledged": review is None,
        "fixture_handoff_owner": Role.REVIEWER.value if review is None else Role.OPERATOR.value,
        "blockers": blockers,
        "release_decision": "HOLD",
        "publish_authorized": False,
        "rollback_authorized": False,
    }


def evaluate_tabletop(
    package: BinaryIO,
    scope: IncidentScope,
    incident: Incident,
    *,
    proof: RecoveryProof | None = None,
    receipt: HandoffReceipt | None = None,
) -> dict:
    """Evaluate a single rehearsal without treating a fixture as a release decision."""
    ci = evaluate(package, expected_binding=scope.binding)
    return _report(scope, incident, ci, proof, receipt)


def _restore_fixture_outcomes() -> tuple[Observation, Observation]:
    with fixture_graph_source() as (source, project):
        scope = {"bound_project": project, "requested_project": project}
        with source.transaction() as connection:
            graph = export_fixture_graph(connection, **scope)
        # A fabricated broken relationship must be rejected before restoring anything.
        broken = dict(graph, steps=[dict(graph["steps"][0], run_id="fixture-run-9")])
        rejected = False
        try:
            with restore_fixture_graph(broken, bound_project=project):
                rejected = False
        except RestorePlanError as error:
            rejected = str(error) == "invalid_fixture_manifest"
        if not rejected:
            raise RuntimeError("invalid fixture restore was accepted")
        with (
            restore_fixture_graph(graph, bound_project=project) as restored,
            restored.transaction() as connection,
        ):
            roundtrip = export_fixture_graph(connection, **scope)
        with source.transaction() as connection:
            source_after = export_fixture_graph(connection, **scope)
        if graph != roundtrip or graph != source_after:
            raise RuntimeError("isolated fixture roundtrip did not verify")
    return Observation.RESTORE_REJECTED, Observation.RESTORE_VERIFIED


def run_tabletop(package: BinaryIO) -> dict:
    """Compose the existing durable pilot and graph restore fixtures into an operator drill."""
    # These values bind this one built-in tabletop to the repository's documented sample.
    binding = FixtureReleaseBinding("fixture-example", "1234567890abcdef" * 2 + "12345678", "1001")
    scope = IncidentScope(binding, "fixture-target-local")
    ci = evaluate(package, expected_binding=binding)

    pilot = run_pilot()
    if (
        pilot["ambiguous_state"] != "unknown"
        or pilot["final_state"] != "succeeded"
        or pilot["accepted_launches"] != 1
        or pilot["attempts"] != 1
    ):
        raise RuntimeError("durable runner fixture did not verify")
    restore_failed, restore_verified = _restore_fixture_outcomes()
    runner = Incident.AMBIGUOUS_ATTEMPT
    restore = Incident.FAILED_RESTORE
    cases = {
        "ambiguous_open": (runner, Observation.UNKNOWN),
        "ambiguous_reconciled": (runner, Observation.RUNNER_TERMINAL_VERIFIED),
        "restore_open": (restore, restore_failed),
        "restore_recovered": (restore, restore_verified),
    }
    reports = {}
    for name, (incident, observation) in cases.items():
        proof = RecoveryProof(scope, incident, observation)
        receipt = HandoffReceipt(scope, incident, Role.REVIEWER, True)
        reports[name] = _report(scope, incident, ci, proof, receipt)
    wrong_target = replace(scope, target="fixture-target-other")
    reports["mismatched_target"] = _report(
        scope, restore, ci, RecoveryProof(wrong_target, restore, restore_verified), None,
    )
    wrong_candidate = replace(scope, binding=replace(binding, candidate="fixture-other"))
    reports["mismatched_candidate"] = _report(
        scope, runner, ci,
        RecoveryProof(wrong_candidate, runner, Observation.RUNNER_TERMINAL_VERIFIED), None,
    )
    return {"schema_version": 1, "evidence_class": "synthetic-only", "scenarios": reports}


def _error(code: str) -> None:
    print(json.dumps({
        "error": code, "release_decision": "HOLD",
        "publish_authorized": False, "rollback_authorized": False,
    }, sort_keys=True))


def main() -> int:
    if sys.argv[1:]:
        _error("invalid_arguments")
        return 2
    try:
        report = run_tabletop(sys.stdin.buffer)
    except Exception:  # noqa: BLE001 - never reflect an environment error in public evidence
        _error("fixture_tabletop_failed")
        return 1
    print(json.dumps(report, sort_keys=True))
    scenarios = report["scenarios"]
    green = {"ambiguous_reconciled", "restore_recovered"}
    passed = all(
        item["release_fixture_valid"]
        and item["incident_verified"] == (name in green)
        and item["handoff_acknowledged"] == (name in green)
        for name, item in scenarios.items()
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
