"""Local/fake release governance and incident rehearsal simulator.

The governance boundary is deliberately non-authoritative.  It can evaluate a
sealed fixture, record deterministic incident observations, and produce a
bounded redacted report, but it never contacts a provider, reads credentials,
changes a target, or authorizes a release by itself.  Real staging evidence and
the two-person owner/reviewer decision remain outside this module.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

_MAX_CAPABILITIES = 32
_MAX_INCIDENT_EVENTS = 32
_MAX_REPORT_BYTES = 32_768
_MAX_REASON_LENGTH = 96
_IDENTIFIER = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_TARGET = re.compile(r"fixture-target-[a-z0-9][a-z0-9-]{0,39}")
_SHA = re.compile(r"[0-9a-f]{40,64}")
_CONFIG = re.compile(r"fixture-config-v[0-9]{1,4}")
_SECRET_KEYS = re.compile(r"(secret|token|password|credential|private|authorization)", re.IGNORECASE)
_PATH = re.compile(r"(?:^|/)(?:home|tmp|var|Users|private|workspace)(?:/|$)", re.IGNORECASE)


class ReleaseDecision(StrEnum):
    """Typed release outcome; HOLD is the safe default."""

    HOLD = "HOLD"
    NO_GO = "NO-GO"
    GO = "GO"


class CheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


class CheckName(StrEnum):
    REVIEWED_HEAD = "reviewed_head"
    SECRET_SAFETY = "secret_safety"
    CAPABILITY = "capability"
    FENCING = "fencing"
    DUPLICATE = "duplicate"
    BACKUP_RESTORE = "backup_restore"
    RETENTION = "retention"
    AUDIT = "audit"
    UNKNOWN = "unknown"
    ROLLBACK = "rollback"
    APPROVALS = "approvals"


class IncidentScenario(StrEnum):
    UNKNOWN_ATTEMPT = "unknown_attempt"
    BACKUP_RESTORE_MISMATCH = "backup_restore_mismatch"
    SECRET_EXPOSURE = "secret_exposure"
    DUPLICATE_MUTATION = "duplicate_mutation"
    STALE_FENCING = "stale_fencing"
    RETENTION_GAP = "retention_gap"
    ROLLBACK_FAILURE = "rollback_failure"


class IncidentOutcome(StrEnum):
    UNRESOLVED = "unresolved"
    CONTAINED = "contained"
    REPLAYED = "replayed"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class PreflightCheck:
    """One bounded, explainable preflight result."""

    name: CheckName
    status: CheckStatus
    reason: str
    severity: str = "hold"

    def __post_init__(self) -> None:
        if not isinstance(self.name, CheckName) or not isinstance(self.status, CheckStatus):
            raise TypeError("invalid_preflight_check")
        if self.severity not in {"hold", "no_go"}:
            raise ValueError("invalid_preflight_severity")
        if not isinstance(self.reason, str) or not 0 < len(self.reason) <= _MAX_REASON_LENGTH:
            raise ValueError("invalid_preflight_reason")

    def safe_dict(self) -> dict[str, str]:
        return {
            "name": self.name.value,
            "status": self.status.value,
            "reason": self.reason,
            "severity": self.severity,
        }


@dataclass(frozen=True, slots=True)
class ReleaseCandidate:
    """All release inputs are opaque fixture values, never raw secrets."""

    candidate_id: str
    commit_sha: str
    target_id: str
    config_revision: str = "fixture-config-v1"
    reviewed_head: str | None = None
    observed_head: str | None = None
    required_capabilities: tuple[str, ...] = ("reviewed_head_pin", "fencing")
    available_capabilities: tuple[str, ...] = ()
    fencing_token: int | None = None
    observed_fencing_token: int | None = None
    secret_material: bool = False
    duplicate_mutation: bool = False
    backup_verified: bool = False
    retention_verified: bool = False
    audit_verified: bool = False
    unknown_attempts: int = 0
    rollback_verified: bool = False
    owner_approval: str | None = None
    reviewer_approval: str | None = None

    def __post_init__(self) -> None:
        _text_id(self.candidate_id, _IDENTIFIER, "invalid_candidate_id")
        _text_id(self.target_id, _TARGET, "invalid_target_id")
        _text_id(self.commit_sha, _SHA, "invalid_commit_sha")
        _text_id(self.config_revision, _CONFIG, "invalid_config_revision")
        for value, reason in (
            (self.reviewed_head, "invalid_reviewed_head"),
            (self.observed_head, "invalid_observed_head"),
        ):
            if value is not None:
                _text_id(value, _SHA, reason)
        for field_name, values in (
            ("required_capabilities", self.required_capabilities),
            ("available_capabilities", self.available_capabilities),
        ):
            if (
                not isinstance(values, tuple)
                or len(values) > _MAX_CAPABILITIES
                or any(
                    not isinstance(value, str)
                    or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,47}", value)
                    for value in values
                )
                or len(set(values)) != len(values)
            ):
                raise ValueError(f"invalid_{field_name}")
        for name, value in (
            ("secret_material", self.secret_material),
            ("duplicate_mutation", self.duplicate_mutation),
            ("backup_verified", self.backup_verified),
            ("retention_verified", self.retention_verified),
            ("audit_verified", self.audit_verified),
            ("rollback_verified", self.rollback_verified),
        ):
            if type(value) is not bool:
                raise TypeError(f"invalid_{name}")
        if type(self.unknown_attempts) is not int or not 0 <= self.unknown_attempts <= _MAX_INCIDENT_EVENTS:
            raise ValueError("invalid_unknown_attempts")
        if self.fencing_token is not None and (
            type(self.fencing_token) is not int or self.fencing_token < 1
        ):
            raise ValueError("invalid_fencing_token")
        if self.observed_fencing_token is not None and (
            type(self.observed_fencing_token) is not int or self.observed_fencing_token < 1
        ):
            raise ValueError("invalid_observed_fencing_token")
        for name, value in (
            ("owner_approval", self.owner_approval),
            ("reviewer_approval", self.reviewer_approval),
        ):
            if value is False:
                object.__setattr__(self, name, None)
            elif value is not None:
                _text_id(value, _IDENTIFIER, f"invalid_{name}")

    @classmethod
    def fixture_ready(cls) -> ReleaseCandidate:
        """Return a deterministic all-checks-passing fixture, still HOLD by default."""
        head = "a" * 40
        return cls(
            candidate_id="fixture-candidate",
            commit_sha=head,
            target_id="fixture-target-main",
            reviewed_head=head,
            observed_head=head,
            required_capabilities=("reviewed_head_pin", "fencing", "backup_restore", "audit"),
            available_capabilities=("reviewed_head_pin", "fencing", "backup_restore", "audit"),
            fencing_token=7,
            observed_fencing_token=7,
            backup_verified=True,
            retention_verified=True,
            audit_verified=True,
            rollback_verified=True,
            owner_approval="fixture-owner",
            reviewer_approval="fixture-reviewer",
        )


@dataclass(frozen=True, slots=True)
class ReleaseEvaluation:
    """Safe preflight output with no authorization capability."""

    decision: ReleaseDecision
    checks: tuple[PreflightCheck, ...]
    candidate_id: str
    target_id: str
    commit_sha: str
    request_go: bool = False

    @property
    def publish_authorized(self) -> bool:
        return False

    @property
    def rollback_authorized(self) -> bool:
        return False

    @property
    def all_checks_passed(self) -> bool:
        return all(check.status is CheckStatus.PASS for check in self.checks)

    def safe_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "evidence_class": "synthetic-only",
            "candidate_id": self.candidate_id,
            "target_id": self.target_id,
            "commit_sha": self.commit_sha,
            "decision": self.decision.value,
            "release_decision": self.decision.value,
            "request_go": self.request_go,
            "all_checks_passed": self.all_checks_passed,
            "publish_authorized": False,
            "rollback_authorized": False,
            "external_effects": False,
            "network_used": False,
            "provider_invoked": False,
            "checks": [check.safe_dict() for check in self.checks],
        }


def _text_id(value: object, pattern: re.Pattern[str], reason: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError(reason)
    return value


def _check(
    name: CheckName,
    passed: bool | None,
    pass_reason: str,
    fail_reason: str,
    *,
    no_go: bool = False,
) -> PreflightCheck:
    if passed is True:
        return PreflightCheck(name, CheckStatus.PASS, pass_reason)
    if passed is None:
        return PreflightCheck(name, CheckStatus.UNKNOWN, fail_reason, "no_go" if no_go else "hold")
    return PreflightCheck(name, CheckStatus.FAIL, fail_reason, "no_go" if no_go else "hold")


def _approval_check(candidate: ReleaseCandidate) -> PreflightCheck:
    owner, reviewer = candidate.owner_approval, candidate.reviewer_approval
    if owner is None or reviewer is None:
        return _check(CheckName.APPROVALS, False, "approvals_present", "two_person_approval_missing")
    if owner == reviewer:
        return _check(CheckName.APPROVALS, False, "approvals_present", "reviewer_not_independent", no_go=True)
    return _check(CheckName.APPROVALS, True, "two_person_approval_present", "approval_missing")


def preflight(candidate: ReleaseCandidate) -> tuple[PreflightCheck, ...]:
    """Run deterministic checks; no check invokes an adapter or external command."""
    if not isinstance(candidate, ReleaseCandidate):
        raise TypeError("release_candidate_required")
    reviewed = candidate.reviewed_head is not None and candidate.observed_head is not None
    checks = [
        _check(
            CheckName.REVIEWED_HEAD,
            None if not reviewed else candidate.reviewed_head == candidate.observed_head,
            "reviewed_head_matches",
            "reviewed_head_drift_or_missing",
            no_go=reviewed,
        ),
        _check(
            CheckName.SECRET_SAFETY,
            not candidate.secret_material,
            "no_secret_material",
            "raw_secret_material_detected",
            no_go=True,
        ),
        _check(
            CheckName.CAPABILITY,
            set(candidate.required_capabilities) <= set(candidate.available_capabilities),
            "required_capabilities_present",
            "required_capability_missing",
        ),
        _check(
            CheckName.FENCING,
            (
                None
                if candidate.fencing_token is None or candidate.observed_fencing_token is None
                else candidate.fencing_token == candidate.observed_fencing_token
            ),
            "fencing_token_current",
            "fencing_token_missing_or_stale",
            no_go=(
                candidate.fencing_token is not None
                and candidate.observed_fencing_token is not None
            ),
        ),
        _check(
            CheckName.DUPLICATE,
            not candidate.duplicate_mutation,
            "no_duplicate_mutation",
            "duplicate_mutation_detected",
            no_go=True,
        ),
        _check(
            CheckName.BACKUP_RESTORE,
            candidate.backup_verified,
            "backup_restore_verified",
            "backup_restore_evidence_missing",
        ),
        _check(
            CheckName.RETENTION,
            candidate.retention_verified,
            "retention_evidence_verified",
            "retention_evidence_missing",
        ),
        _check(
            CheckName.AUDIT,
            candidate.audit_verified,
            "audit_fingerprint_verified",
            "audit_evidence_missing",
        ),
        _check(
            CheckName.UNKNOWN,
            candidate.unknown_attempts == 0,
            "no_unresolved_unknown",
            "unresolved_unknown_attempt",
            no_go=True,
        ),
        _check(
            CheckName.ROLLBACK,
            candidate.rollback_verified,
            "rollback_path_verified",
            "rollback_evidence_missing",
        ),
        _approval_check(candidate),
    ]
    return tuple(checks)


def evaluate_release(
    candidate: ReleaseCandidate,
    *,
    request_go: bool = False,
) -> ReleaseEvaluation:
    """Evaluate a candidate while keeping release/publish authority disabled."""
    if type(request_go) is not bool:
        raise TypeError("request_go_must_be_bool")
    checks = preflight(candidate)
    no_go = any(check.status is not CheckStatus.PASS and check.severity == "no_go" for check in checks)
    incomplete = any(check.status is not CheckStatus.PASS for check in checks)
    if no_go:
        decision = ReleaseDecision.NO_GO
    elif incomplete or not request_go:
        decision = ReleaseDecision.HOLD
    else:
        decision = ReleaseDecision.GO
    return ReleaseEvaluation(
        decision,
        checks,
        candidate.candidate_id,
        candidate.target_id,
        candidate.commit_sha,
        request_go,
    )


# Short aliases keep the API discoverable for CLI and adapter authors.
evaluate = evaluate_release
run_preflight = preflight


@dataclass(frozen=True, slots=True)
class RehearsalEvent:
    """Opaque deterministic incident event; payload is never echoed unredacted."""

    event_id: str
    scenario: IncidentScenario
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _text_id(self.event_id, _IDENTIFIER, "invalid_event_id")
        if not isinstance(self.scenario, IncidentScenario):
            raise TypeError("invalid_incident_scenario")
        if not isinstance(self.payload, Mapping):
            raise TypeError("incident_payload_must_be_mapping")
        try:
            encoded = json.dumps(self.payload, sort_keys=True, separators=(",", ":")).encode()
        except (TypeError, ValueError):
            raise ValueError("incident_payload_not_json") from None
        if len(encoded) > 4096:
            raise ValueError("incident_payload_too_large")


@dataclass(frozen=True, slots=True)
class RehearsalResult:
    event_id: str
    scenario: IncidentScenario
    outcome: IncidentOutcome
    reason: str
    recovery_action: str
    digest: str
    replayed: bool = False

    def safe_dict(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "scenario": self.scenario.value,
            "outcome": self.outcome.value,
            "reason": self.reason,
            "recovery_action": self.recovery_action,
            "payload_digest": self.digest,
            "replayed": self.replayed,
            "release_decision": (
                ReleaseDecision.NO_GO.value
                if self.outcome in (IncidentOutcome.UNRESOLVED, IncidentOutcome.CONFLICT)
                else ReleaseDecision.HOLD.value
            ),
            "publish_authorized": False,
            "external_effects": False,
        }


@dataclass(slots=True)
class RehearsalLedger:
    """Bounded idempotency ledger for deterministic replay and conflict handling."""

    _events: dict[str, str] = field(default_factory=dict)
    _max_events: int = _MAX_INCIDENT_EVENTS

    def apply(self, event: RehearsalEvent) -> RehearsalResult:
        if not isinstance(event, RehearsalEvent):
            raise TypeError("rehearsal_event_required")
        if len(self._events) >= self._max_events and event.event_id not in self._events:
            raise ValueError("incident_event_limit_exceeded")
        digest = _payload_digest(event.payload)
        previous = self._events.get(event.event_id)
        if previous is not None:
            if previous == digest:
                return _result_for(event, IncidentOutcome.REPLAYED, "idempotent_replay", digest, True)
            return _result_for(event, IncidentOutcome.CONFLICT, "idempotency_conflict", digest, False)
        self._events[event.event_id] = digest
        outcome, reason, _ = _scenario_outcome(event.scenario)
        return _result_for(event, outcome, reason, digest, False)


def _payload_digest(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _scenario_outcome(scenario: IncidentScenario) -> tuple[IncidentOutcome, str, str]:
    values = {
        IncidentScenario.UNKNOWN_ATTEMPT: (
            IncidentOutcome.UNRESOLVED,
            "unknown_requires_reconciliation",
            "freeze_and_reconcile_without_relaunch",
        ),
        IncidentScenario.BACKUP_RESTORE_MISMATCH: (
            IncidentOutcome.UNRESOLVED,
            "backup_restore_mismatch",
            "restore_to_isolated_copy_and_verify_digest",
        ),
        IncidentScenario.SECRET_EXPOSURE: (
            IncidentOutcome.UNRESOLVED,
            "secret_safety_violation",
            "freeze_claims_and_rotate_reference_only",
        ),
        IncidentScenario.DUPLICATE_MUTATION: (
            IncidentOutcome.UNRESOLVED,
            "duplicate_mutation_detected",
            "freeze_and_reconcile_idempotency_ledger",
        ),
        IncidentScenario.STALE_FENCING: (
            IncidentOutcome.UNRESOLVED,
            "stale_fencing_token",
            "fence_stale_writer_and_recover",
        ),
        IncidentScenario.RETENTION_GAP: (
            IncidentOutcome.CONTAINED,
            "retention_window_requires_evidence",
            "hold_release_and_verify_retention",
        ),
        IncidentScenario.ROLLBACK_FAILURE: (
            IncidentOutcome.UNRESOLVED,
            "rollback_not_verified",
            "hold_release_and_verify_rollback_copy",
        ),
    }
    return values[scenario]


def _result_for(
    event: RehearsalEvent,
    outcome: IncidentOutcome,
    reason: str,
    digest: str,
    replayed: bool,
) -> RehearsalResult:
    _, _, recovery_action = _scenario_outcome(event.scenario)
    return RehearsalResult(event.event_id, event.scenario, outcome, reason, recovery_action, digest, replayed)


def simulate_incident(
    scenario: IncidentScenario | str,
    *,
    replay: bool = False,
    conflict: bool = False,
) -> dict[str, object]:
    """Run a deterministic incident scenario with idempotent replay/conflict checks."""
    try:
        selected = scenario if isinstance(scenario, IncidentScenario) else IncidentScenario(scenario)
    except (TypeError, ValueError):
        return {
            "schema_version": 1,
            "evidence_class": "synthetic-only",
            "outcome": IncidentOutcome.CONFLICT.value,
            "reason": "unsupported_incident_scenario",
            "release_decision": ReleaseDecision.NO_GO.value,
            "publish_authorized": False,
            "external_effects": False,
        }
    ledger = RehearsalLedger()
    base = RehearsalEvent(
        "fixture-incident",
        selected,
        {"marker": "fixture-event", "secret_ref": "fixture-secret-ref"},
    )
    result = ledger.apply(base)
    if replay or conflict:
        changed = dict(base.payload)
        if conflict:
            changed["marker"] = "fixture-conflicting-event"
        second = ledger.apply(RehearsalEvent(base.event_id, selected, changed))
        result = second
    return bounded_report(result.safe_dict())


def redact_report(value: object) -> object:
    """Recursively redact secret-like keys and filesystem-looking strings."""
    if isinstance(value, Mapping):
        return {
            str(key): "<redacted>"
            if _SECRET_KEYS.search(str(key))
            else redact_report(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_report(item) for item in value[:_MAX_INCIDENT_EVENTS]]
    if isinstance(value, tuple):
        return [redact_report(item) for item in value[:_MAX_INCIDENT_EVENTS]]
    if isinstance(value, str):
        if _PATH.search(value) or value.startswith("sk-"):
            return "<redacted>"
        return value[:_MAX_REASON_LENGTH]
    return value


def bounded_report(value: object) -> dict[str, object]:
    """Return a deterministic, bounded JSON-safe report with no raw secret/path."""
    try:
        source_size = len(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
    except (TypeError, ValueError):
        source_size = _MAX_REPORT_BYTES + 1
    safe = redact_report(value)
    if not isinstance(safe, dict):
        safe = {"value": safe}
    safe.setdefault("schema_version", 1)
    safe.setdefault("evidence_class", "synthetic-only")
    safe.setdefault("report_truncated", False)
    safe.setdefault("publish_authorized", False)
    safe.setdefault("external_effects", False)
    raw = json.dumps(safe, sort_keys=True, separators=(",", ":")).encode()
    if source_size <= _MAX_REPORT_BYTES and len(raw) <= _MAX_REPORT_BYTES:
        return safe
    return {
        "schema_version": 1,
        "evidence_class": "synthetic-only",
        "report_truncated": True,
        "reason": "report_too_large",
        "release_decision": ReleaseDecision.HOLD.value,
        "publish_authorized": False,
        "external_effects": False,
    }


def _fixture_candidate() -> ReleaseCandidate:
    return ReleaseCandidate.fixture_ready()


def main(argv: list[str] | None = None) -> int:
    """CLI for local/fake governance and incident rehearsal only."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == [] or args == ["--request-go"]:
        candidate = _fixture_candidate()
        evaluation = evaluate_release(candidate, request_go=args == ["--request-go"])
        output: dict[str, object] = {
            "release": evaluation.safe_dict(),
            "incidents": {
                name.value: simulate_incident(name)
                for name in IncidentScenario
            },
        }
        print(json.dumps(bounded_report(output), sort_keys=True))
        return 0
    if len(args) == 2 and args[0] == "incident":
        print(json.dumps(simulate_incident(args[1]), sort_keys=True))
        return 0
    print(json.dumps({
        "schema_version": 1,
        "release_decision": ReleaseDecision.HOLD.value,
        "publish_authorized": False,
        "error": "invalid_arguments",
    }, sort_keys=True))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
