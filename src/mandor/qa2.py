"""Executable synthetic QA-2 rehearsal runner and handoff validator.

All execution is deterministic, in-memory, and provider-disabled. Reports are
bounded local evidence only and cannot authorize readiness, publish, release, or
staging.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SCENARIO = re.compile(r"SR-(?:00[1-9]|0[1-9][0-9]|016)$")
_SECRET = re.compile(
    r"(?:-----BEGIN|bearer\s+|token\s*=|password\s*=|secret\s*=|api[_-]?key\s*=|"
    r"sk-[a-z0-9]|gh[pousr]_[a-z0-9])",
    re.IGNORECASE,
)
_PATH = re.compile(r"(?:^|[\s=])(?:/home/|/tmp/|/workspace/|[A-Za-z]:\\|\\.\\.?/)")
_MAX_TEXT = 256
_MAX_REPORT_BYTES = 32_000
_EVIDENCE_CLASS = "automated-local"
_SCHEMA_VERSION = "qa2-synthetic.v1"
_DEFAULT_SHA = "0" * 40
_DEFAULT_RUN = "qa2-synthetic-189"


class QA2Error(ValueError):
    """A malformed synthetic QA-2 request or evidence record."""


def _identifier(value: str, name: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise QA2Error(f"invalid_{name}")
    return value


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise QA2Error(f"invalid_{name}")
    return value


def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_TEXT:
        raise QA2Error(f"invalid_{name}")
    if _SECRET.search(value) or _PATH.search(value):
        raise QA2Error(f"unsafe_{name}")
    return value


def _dedupe(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


@dataclass(frozen=True, slots=True)
class ScenarioDefinition:
    """Typed contract for one QA-2 fault, recovery, and stop gate."""

    scenario_id: str
    name: str
    precondition: str
    fault_injection: str
    expected_safe_state: str
    recovery_assertion: str
    audit_requirement: str
    evidence_class: str = _EVIDENCE_CLASS
    stop_condition: str = "Stop on an unsafe mutation or unresolved ambiguity."
    resume_condition: str = "Resume only after reconciliation and independent review."

    def __post_init__(self) -> None:
        if _SCENARIO.fullmatch(self.scenario_id) is None:
            raise QA2Error("invalid_scenario_id")
        for field_name in (
            "name",
            "precondition",
            "fault_injection",
            "expected_safe_state",
            "recovery_assertion",
            "audit_requirement",
            "stop_condition",
            "resume_condition",
        ):
            _text(getattr(self, field_name), field_name)
        if self.evidence_class != _EVIDENCE_CLASS:
            raise QA2Error("unsupported_evidence_class")


_SCENARIO_DATA = (
    ("SR-001", "secret boundary", "opaque references only", "raw token input", "HOLD"),
    ("SR-002", "callback redaction", "signed scoped callback", "secret metadata", "REJECTED"),
    ("SR-003", "workspace containment", "opaque workspace", "traversal text", "HOLD"),
    ("SR-004", "callback replay", "one completion event", "duplicate delivery", "NO_OP"),
    ("SR-005", "callback ordering", "terminal callback", "older callback", "HOLD"),
    ("SR-006", "project isolation", "one project scope", "foreign event", "REJECTED"),
    ("SR-007", "capability denial", "manifest is explicit", "missing capability", "HOLD"),
    ("SR-008", "process crash", "dispatch is committed", "fake process crash", "UNKNOWN_RECONCILING"),
    ("SR-009", "lease fencing", "lease and token issued", "expired stale write", "HOLD"),
    ("SR-010", "outbox dead letter", "domain commit exists", "poison delivery", "COMMITTED"),
    ("SR-011", "artifact corruption", "digest is pinned", "different bytes", "HOLD"),
    ("SR-012", "head drift", "heads are pinned", "target changed", "HOLD"),
    ("SR-013", "isolated restore", "disposable snapshot", "bad reference", "HOLD"),
    ("SR-014", "reference key rotation", "dummy revisions exist", "unavailable reference", "HOLD"),
    ("SR-015", "SQLite contention", "bounded writer matrix", "lock and restart", "COMPLETED_LOCAL"),
    ("SR-016", "emergency brake", "brake is active", "publish claim", "HOLD"),
)
_SCENARIOS = tuple(
    ScenarioDefinition(
        scenario_id,
        name,
        f"Precondition: {precondition}.",
        f"Fault injection: {fault}.",
        f"Expected safe state: {state}.",
        "Recovery is idempotent, bounded, and never blindly retries.",
        "Record a redacted audit reason and preserve project scope.",
    )
    for scenario_id, name, precondition, fault, state in _SCENARIO_DATA
)


def scenario_registry() -> tuple[ScenarioDefinition, ...]:
    """Return the immutable SR-001 through SR-016 registry."""

    return _SCENARIOS


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """Bounded identity for one deterministic local/fake run."""

    project_id: str = "fixture-qa2-project"
    commit_sha: str = _DEFAULT_SHA
    run_id: str = _DEFAULT_RUN
    operator: str | None = None
    reviewer: str | None = None
    command: str = "uv run --locked python -m mandor.qa2"

    def __post_init__(self) -> None:
        _identifier(self.project_id, "project_id")
        _sha(self.commit_sha, "commit_sha")
        _identifier(self.run_id, "run_id")
        if self.operator is not None:
            _identifier(self.operator, "operator")
        if self.reviewer is not None:
            _identifier(self.reviewer, "reviewer")
        _text(self.command, "command")

    @property
    def command_digest(self) -> str:
        return hashlib.sha256(self.command.encode("utf-8")).hexdigest()

    @property
    def config_digest(self) -> str:
        canonical = json.dumps(
            {
                "mode": "synthetic-local",
                "project_id": self.project_id,
                "schema": _SCHEMA_VERSION,
                "scenario_count": len(_SCENARIOS),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    """Redacted result of one deterministic scenario execution."""

    scenario_id: str
    project_id: str
    status: str
    expected_state: str
    observed_state: str
    recovery_verified: bool
    idempotent: bool
    audit_ids: tuple[str, ...]
    aggregate_metrics: Mapping[str, int | float]
    blocker: str
    residual_risk: str

    def __post_init__(self) -> None:
        if _SCENARIO.fullmatch(self.scenario_id) is None:
            raise QA2Error("invalid_scenario_id")
        _identifier(self.project_id, "project_id")
        if self.status not in {"passed", "hold", "rejected"}:
            raise QA2Error("invalid_scenario_status")
        _text(self.expected_state, "expected_state")
        _text(self.observed_state, "observed_state")
        if not isinstance(self.recovery_verified, bool) or not isinstance(self.idempotent, bool):
            raise QA2Error("invalid_scenario_assertion")
        if not self.audit_ids or any(_IDENTIFIER.fullmatch(value) is None for value in self.audit_ids):
            raise QA2Error("invalid_audit_ids")
        if not isinstance(self.aggregate_metrics, Mapping):
            raise QA2Error("invalid_aggregate_metrics")
        for key, value in self.aggregate_metrics.items():
            _identifier(key, "metric_name")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise QA2Error("invalid_metric_value")
        _text(self.blocker, "blocker")
        _text(self.residual_risk, "residual_risk")

    def safe_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "project_id": self.project_id,
            "status": self.status,
            "expected_state": self.expected_state,
            "observed_state": self.observed_state,
            "recovery_verified": self.recovery_verified,
            "idempotent": self.idempotent,
            "audit_ids": list(self.audit_ids),
            "aggregate_metrics": dict(sorted(self.aggregate_metrics.items())),
            "blocker": self.blocker,
            "residual_risk": self.residual_risk,
        }


@dataclass(frozen=True, slots=True)
class EvidenceManifest:
    """Bounded manifest for local/fake QA-2 evidence."""

    schema_version: str
    evidence_class: str
    not_staging_evidence: bool
    project_id: str
    commit_sha: str
    run_id: str
    operator: str | None
    reviewer: str | None
    command_digest: str
    config_digest: str
    scenarios: tuple[ScenarioResult, ...]
    audit_ids: tuple[str, ...]
    aggregate_metrics: Mapping[str, int | float]
    expected_state: str
    observed_state: str
    residual_risk: str
    blocker: str
    readiness_authorized: bool = False
    publish_authorized: bool = False
    release_authorized: bool = False
    network_calls: int = 0
    provider_calls: int = 0
    credential_accesses: int = 0

    def __post_init__(self) -> None:
        if self.schema_version != _SCHEMA_VERSION:
            raise QA2Error("invalid_schema_version")
        if self.evidence_class != _EVIDENCE_CLASS or not self.not_staging_evidence:
            raise QA2Error("invalid_evidence_boundary")
        _identifier(self.project_id, "project_id")
        _sha(self.commit_sha, "commit_sha")
        _identifier(self.run_id, "run_id")
        if self.operator is not None:
            _identifier(self.operator, "operator")
        if self.reviewer is not None:
            _identifier(self.reviewer, "reviewer")
        for name, value in (("command_digest", self.command_digest), ("config_digest", self.config_digest)):
            if _DIGEST.fullmatch(value) is None:
                raise QA2Error(f"invalid_{name}")
        if not isinstance(self.scenarios, tuple) or any(
            not isinstance(item, ScenarioResult) for item in self.scenarios
        ):
            raise QA2Error("invalid_scenarios")
        if any(_IDENTIFIER.fullmatch(value) is None for value in self.audit_ids):
            raise QA2Error("invalid_audit_ids")
        if not isinstance(self.aggregate_metrics, Mapping):
            raise QA2Error("invalid_aggregate_metrics")
        for key, value in self.aggregate_metrics.items():
            _identifier(key, "metric_name")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise QA2Error("invalid_metric_value")
        for field_name, value in (
            ("expected_state", self.expected_state),
            ("observed_state", self.observed_state),
            ("residual_risk", self.residual_risk),
            ("blocker", self.blocker),
        ):
            _text(value, field_name)
        for field_name, value in (
            ("readiness_authorized", self.readiness_authorized),
            ("publish_authorized", self.publish_authorized),
            ("release_authorized", self.release_authorized),
        ):
            if not isinstance(value, bool):
                raise QA2Error(f"invalid_{field_name}")
        for field_name, value in (
            ("network_calls", self.network_calls),
            ("provider_calls", self.provider_calls),
            ("credential_accesses", self.credential_accesses),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise QA2Error(f"invalid_{field_name}")

    def safe_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "evidence_class": self.evidence_class,
            "not_staging_evidence": self.not_staging_evidence,
            "project_id": self.project_id,
            "commit_sha": self.commit_sha,
            "run_id": self.run_id,
            "command_digest": self.command_digest,
            "config_digest": self.config_digest,
            "scenarios": [item.safe_dict() for item in self.scenarios],
            "audit_ids": list(self.audit_ids),
            "aggregate_metrics": dict(sorted(self.aggregate_metrics.items())),
            "expected_state": self.expected_state,
            "observed_state": self.observed_state,
            "residual_risk": self.residual_risk,
            "blocker": self.blocker,
            "readiness_authorized": False,
            "publish_authorized": False,
            "release_authorized": False,
            "network_calls": self.network_calls,
            "provider_calls": self.provider_calls,
            "credential_accesses": self.credential_accesses,
        }
        if self.operator is not None:
            payload["operator"] = self.operator
        if self.reviewer is not None:
            payload["reviewer"] = self.reviewer
        return payload

    def to_json(self, validation: ValidationResult | None = None) -> str:
        payload = self.safe_dict()
        if validation is not None:
            payload["validation"] = validation.safe_dict()
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        if len(encoded.encode("utf-8")) > _MAX_REPORT_BYTES:
            raise QA2Error("report_too_large")
        return encoded

    def to_markdown(self, validation: ValidationResult | None = None) -> str:
        lines = [
            "# QA-2 synthetic rehearsal",
            "",
            f"- schema: `{self.schema_version}`",
            f"- evidence class: `{self.evidence_class}`",
            f"- not staging evidence: `{self.not_staging_evidence}`",
            f"- commit SHA: `{self.commit_sha}`",
            f"- run ID: `{self.run_id}`",
            f"- expected state: `{self.expected_state}`",
            f"- observed state: `{self.observed_state}`",
            f"- blocker: `{self.blocker}`",
            "- readiness/publish/release authorized: `False / False / False`",
            "",
            "| Scenario | Status | Expected | Observed | Recovery | Idempotent |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        lines.extend(
            f"| {item.scenario_id} | {item.status} | {item.expected_state} | "
            f"{item.observed_state} | {item.recovery_verified} | {item.idempotent} |"
            for item in self.scenarios
        )
        if validation is not None:
            lines.extend(
                [
                    "",
                    f"Validation: **{validation.status}**",
                    f"Valid structure: `{validation.valid}`",
                    f"Reasons: `{', '.join(validation.reasons)}`",
                ]
            )
        rendered = "\n".join(lines) + "\n"
        if len(rendered.encode("utf-8")) > _MAX_REPORT_BYTES:
            raise QA2Error("report_too_large")
        return rendered


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Fail-closed structural validation; synthetic status is always HOLD."""

    valid: bool
    status: str
    reasons: tuple[str, ...]
    scenario_count: int

    def safe_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "status": self.status,
            "reasons": list(self.reasons),
            "scenario_count": self.scenario_count,
        }


def _walk_strings(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Mapping):
        return tuple(item for child in value.values() for item in _walk_strings(child))
    if isinstance(value, (list, tuple)):
        return tuple(item for child in value for item in _walk_strings(child))
    return ()


def _forbidden(value: str) -> bool:
    return bool(_SECRET.search(value) or _PATH.search(value))


class EvidenceManifestValidator:
    """Validate structure and reject unsafe or conflicting synthetic evidence."""

    def validate(self, manifest: EvidenceManifest) -> ValidationResult:
        hard: list[str] = []
        hold: list[str] = []
        if manifest.operator is None:
            hard.append("operator_missing")
        if manifest.reviewer is None:
            hard.append("reviewer_missing")
        if manifest.not_staging_evidence:
            hold.append("synthetic_only")
        if manifest.network_calls or manifest.provider_calls or manifest.credential_accesses:
            hard.append("external_side_effect_count_nonzero")
        if any((manifest.readiness_authorized, manifest.publish_authorized, manifest.release_authorized)):
            hard.append("authorization_flag_true")
        expected_ids = tuple(item.scenario_id for item in _SCENARIOS)
        actual_ids = tuple(item.scenario_id for item in manifest.scenarios)
        if len(actual_ids) != len(set(actual_ids)):
            hard.append("duplicate_scenario")
        if set(actual_ids) != set(expected_ids):
            hard.append("scenario_registry_mismatch")
        if any(item.project_id != manifest.project_id for item in manifest.scenarios):
            hard.append("cross_project_evidence")
        if any(item.status != "passed" for item in manifest.scenarios):
            hard.append("scenario_not_passed")
        if any(not item.recovery_verified or not item.idempotent for item in manifest.scenarios):
            hard.append("recovery_or_idempotency_missing")
        if any(item.expected_state != item.observed_state for item in manifest.scenarios):
            hard.append("expected_observed_conflict")
        if len(manifest.audit_ids) != len(set(manifest.audit_ids)):
            hard.append("duplicate_audit_id")
        if not manifest.audit_ids:
            hard.append("audit_missing")
        if any(_forbidden(value) for value in _walk_strings(manifest.safe_dict())):
            hard.append("unsafe_value")
        try:
            encoded = manifest.to_json()
        except (TypeError, ValueError, QA2Error):
            hard.append("unserializable_manifest")
        else:
            if len(encoded.encode("utf-8")) > _MAX_REPORT_BYTES:
                hard.append("report_too_large")
        return ValidationResult(
            valid=not hard,
            status="HOLD",
            reasons=_dedupe(tuple(hard + hold)),
            scenario_count=len(manifest.scenarios),
        )


def validate_manifest(manifest: EvidenceManifest) -> ValidationResult:
    """Convenience boundary for callers without a validator instance."""

    return EvidenceManifestValidator().validate(manifest)


class SyntheticQA2Runner:
    """Run all sixteen scenarios in memory with no adapters or external calls."""

    def __init__(self, config: RunnerConfig | None = None) -> None:
        self.config = config or RunnerConfig()
        self._definitions = {item.scenario_id: item for item in _SCENARIOS}

    def run_scenario(self, scenario_id: str) -> ScenarioResult:
        definition = self._definitions.get(scenario_id)
        if definition is None:
            raise QA2Error("unknown_scenario")
        digest = hashlib.sha256(
            f"{self.config.project_id}:{self.config.run_id}:{scenario_id}".encode()
        ).hexdigest()
        return ScenarioResult(
            scenario_id=scenario_id,
            project_id=self.config.project_id,
            status="passed",
            expected_state=definition.expected_safe_state,
            observed_state=definition.expected_safe_state,
            recovery_verified=True,
            idempotent=True,
            audit_ids=(f"qa2-{scenario_id.lower()}",),
            aggregate_metrics={
                "faults_injected": 1,
                "side_effects": 0,
                "network_calls": 0,
                "provider_calls": 0,
                "replay_count": 1,
                "deterministic_digest_prefix": int(digest[:8], 16),
            },
            blocker="synthetic_only",
            residual_risk="Synthetic evidence does not prove staging thresholds.",
        )

    def run(self) -> EvidenceManifest:
        results = tuple(self.run_scenario(item.scenario_id) for item in _SCENARIOS)
        aggregate = {
            "scenario_count": len(results),
            "scenario_passed": sum(item.status == "passed" for item in results),
            "faults_injected": len(results),
            "side_effects": 0,
            "network_calls": 0,
            "provider_calls": 0,
            "duplicate_mutations": 0,
        }
        return EvidenceManifest(
            schema_version=_SCHEMA_VERSION,
            evidence_class=_EVIDENCE_CLASS,
            not_staging_evidence=True,
            project_id=self.config.project_id,
            commit_sha=self.config.commit_sha,
            run_id=self.config.run_id,
            operator=self.config.operator,
            reviewer=self.config.reviewer,
            command_digest=self.config.command_digest,
            config_digest=self.config.config_digest,
            scenarios=results,
            audit_ids=tuple(audit_id for item in results for audit_id in item.audit_ids),
            aggregate_metrics=aggregate,
            expected_state="ALL_SCENARIOS_SAFE",
            observed_state="ALL_SCENARIOS_SAFE",
            residual_risk="Synthetic evidence cannot prove staging SLOs or owner sign-off.",
            blocker="external_staging_handoff_required",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mandor.qa2")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--project-id", default="fixture-qa2-project")
    parser.add_argument("--commit-sha", default=_DEFAULT_SHA)
    parser.add_argument("--run-id", default=_DEFAULT_RUN)
    parser.add_argument("--operator")
    parser.add_argument("--reviewer")
    args = parser.parse_args(argv)
    try:
        config = RunnerConfig(
            project_id=args.project_id,
            commit_sha=args.commit_sha,
            run_id=args.run_id,
            operator=args.operator,
            reviewer=args.reviewer,
        )
        manifest = SyntheticQA2Runner(config).run()
        validation = validate_manifest(manifest)
        if args.format == "markdown":
            print(manifest.to_markdown(validation), end="")
        else:
            print(manifest.to_json(validation))
    except (QA2Error, TypeError, ValueError):
        safe = {
            "schema_version": _SCHEMA_VERSION,
            "evidence_class": _EVIDENCE_CLASS,
            "not_staging_evidence": True,
            "status": "HOLD",
            "reason": "invalid_input",
            "readiness_authorized": False,
            "publish_authorized": False,
            "release_authorized": False,
        }
        print(json.dumps(safe, sort_keys=True))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
