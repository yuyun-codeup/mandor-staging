"""Typed, fail-closed readiness evaluation for local/fake boundaries.

The evaluator consumes injected evidence and never contacts providers, resolves
credential values, mutates canonical state, or grants publish permission.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

_OPAQUE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


class ReadinessReason(StrEnum):
    PROJECT_SCOPE_MISMATCH = "project_scope_mismatch"
    CONFIG_INVALID = "config_invalid"
    SCHEMA_VERSION_MISMATCH = "schema_version_mismatch"
    STORAGE_INTEGRITY_FAILED = "storage_integrity_failed"
    MISSING_CAPABILITY = "missing_capability"
    CAPABILITY_UNHEALTHY = "capability_unhealthy"
    MISSING_SECRET_REFERENCE = "missing_secret_reference"
    SECRET_REFERENCE_UNAVAILABLE = "secret_reference_unavailable"
    QUEUE_BACKLOG = "queue_backlog"
    OUTBOX_BACKLOG = "outbox_backlog"
    DEAD_LETTER_BACKLOG = "dead_letter_backlog"
    RECOVERY_BACKLOG = "recovery_backlog"
    BACKUP_UNAVAILABLE = "backup_unavailable"
    BACKUP_STALE = "backup_stale"
    AUDIT_UNAVAILABLE = "audit_unavailable"
    EMERGENCY_BRAKE_ACTIVE = "emergency_brake_active"
    METRIC_UNAVAILABLE = "metric_unavailable"


@dataclass(frozen=True)
class SecretReference:
    """Opaque secret reference status; no secret value is accepted."""

    name: str
    available: bool

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _OPAQUE_REF.fullmatch(self.name):
            raise ValueError("secret reference must be a bounded opaque identifier")
        if not isinstance(self.available, bool):
            raise TypeError("secret reference availability must be boolean")


@dataclass(frozen=True)
class ReadinessInput:
    """Injected local/fake evidence used to evaluate one project scope."""

    project_id: str
    schema_version: int | None
    expected_schema_version: int | None
    integrity_ok: bool | None
    config_valid: bool | None
    required_capabilities: tuple[str, ...]
    capabilities: Mapping[str, bool]
    secret_refs: tuple[SecretReference, ...]
    queue_depth: int | None
    queue_limit: int | None
    outbox_age_seconds: float | None
    outbox_age_limit_seconds: float | None
    dead_letter_count: int | None
    dead_letter_limit: int | None
    recovery_count: int | None
    recovery_limit: int | None
    backup_valid: bool | None
    backup_age_seconds: float | None
    backup_max_age_seconds: float | None
    audit_available: bool | None
    emergency_brake_active: bool | None

    def __post_init__(self) -> None:
        if not isinstance(self.project_id, str) or not _OPAQUE_REF.fullmatch(self.project_id):
            raise ValueError("project_id must be a bounded opaque identifier")
        for value in (self.schema_version, self.expected_schema_version):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError("schema versions must be integers or None")
            if value is not None and value < 0:
                raise ValueError("schema versions must be non-negative")
        if not isinstance(self.required_capabilities, tuple) or not self.required_capabilities:
            raise ValueError("required_capabilities must be an explicit non-empty tuple")
        if any(
            not isinstance(item, str) or not item.strip() or not _OPAQUE_REF.fullmatch(item)
            for item in self.required_capabilities
        ):
            raise ValueError("capability names must be bounded identifiers")
        if not isinstance(self.capabilities, Mapping):
            raise TypeError("capabilities must be a mapping")
        if any(
            not isinstance(key, str)
            or not key.strip()
            or not _OPAQUE_REF.fullmatch(key)
            or not isinstance(value, bool)
            for key, value in self.capabilities.items()
        ):
            raise TypeError("capability keys must be bounded and values must be boolean")
        if not isinstance(self.secret_refs, tuple) or any(
            not isinstance(reference, SecretReference) for reference in self.secret_refs
        ):
            raise TypeError("secret_refs must be a tuple of SecretReference values")
        for value in (
            self.queue_depth,
            self.queue_limit,
            self.dead_letter_count,
            self.dead_letter_limit,
            self.recovery_count,
            self.recovery_limit,
        ):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError("count and limit values must be integers")
            if value is not None and value < 0:
                raise ValueError("count and limit values must be non-negative")
        for value in (
            self.outbox_age_seconds,
            self.outbox_age_limit_seconds,
            self.backup_age_seconds,
            self.backup_max_age_seconds,
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
            ):
                raise TypeError("age values must be numbers")
            if value is not None and value < 0:
                raise ValueError("age values must be non-negative")
        for value in (
            self.integrity_ok,
            self.config_valid,
            self.backup_valid,
            self.audit_available,
            self.emergency_brake_active,
        ):
            if value is not None and not isinstance(value, bool):
                raise TypeError("boolean readiness evidence must be boolean or None")


@dataclass(frozen=True)
class CheckResult:
    """Safe result for one readiness check."""

    name: str
    passed: bool
    reason_code: ReadinessReason | None
    message: str

    def safe_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "passed": self.passed,
            "reason_code": self.reason_code.value if self.reason_code else None,
            "message": self.message,
        }


@dataclass(frozen=True)
class LivenessReport:
    """Process liveness, deliberately independent of readiness."""

    alive: bool
    reason_code: str | None
    message: str

    def safe_dict(self) -> dict[str, object]:
        return {
            "alive": self.alive,
            "reason_code": self.reason_code,
            "message": self.message,
        }


@dataclass(frozen=True)
class ReadinessReport:
    """Fail-closed readiness result; readiness is not publish authorization."""

    project_id: str
    ready: bool
    checks: tuple[CheckResult, ...]

    def safe_dict(self) -> dict[str, object]:
        return {
            "project_id": self.project_id,
            "ready": self.ready,
            "checks": [check.safe_dict() for check in self.checks],
            "publish_authorized": False,
        }

    @property
    def failed_reasons(self) -> tuple[ReadinessReason, ...]:
        return tuple(
            check.reason_code
            for check in self.checks
            if not check.passed and check.reason_code is not None
        )


class ReadinessEvaluator:
    """Evaluate injected evidence without defaults that can make readiness true."""

    def evaluate(self, evidence: ReadinessInput, *, requested_project_id: str | None = None) -> ReadinessReport:
        if requested_project_id is not None and (
            not isinstance(requested_project_id, str)
            or not _OPAQUE_REF.fullmatch(requested_project_id)
        ):
            raise ValueError("requested_project_id must be a bounded identifier")
        checks = [
            self._project_scope(evidence, requested_project_id),
            self._boolean_check(
                "config",
                evidence.config_valid,
                ReadinessReason.CONFIG_INVALID,
                "configuration revision is invalid or unavailable",
                "configuration revision is valid",
            ),
            self._schema(evidence),
            self._boolean_check(
                "storage_integrity",
                evidence.integrity_ok,
                ReadinessReason.STORAGE_INTEGRITY_FAILED,
                "storage integrity evidence is unavailable or failed",
                "storage integrity check passed",
            ),
            self._capabilities(evidence),
            self._secrets(evidence),
            self._threshold(
                "queue",
                evidence.queue_depth,
                evidence.queue_limit,
                ReadinessReason.QUEUE_BACKLOG,
                "queue evidence is unavailable or exceeds its limit",
            ),
            self._threshold(
                "outbox",
                evidence.outbox_age_seconds,
                evidence.outbox_age_limit_seconds,
                ReadinessReason.OUTBOX_BACKLOG,
                "outbox age evidence is unavailable or exceeds its limit",
            ),
            self._threshold(
                "dead_letters",
                evidence.dead_letter_count,
                evidence.dead_letter_limit,
                ReadinessReason.DEAD_LETTER_BACKLOG,
                "dead-letter evidence is unavailable or exceeds its limit",
            ),
            self._threshold(
                "recovery",
                evidence.recovery_count,
                evidence.recovery_limit,
                ReadinessReason.RECOVERY_BACKLOG,
                "recovery evidence is unavailable or exceeds its limit",
            ),
            self._backup(evidence),
            self._boolean_check(
                "audit",
                evidence.audit_available,
                ReadinessReason.AUDIT_UNAVAILABLE,
                "audit evidence is unavailable",
                "audit evidence is available",
            ),
            self._emergency_brake(evidence),
        ]
        return ReadinessReport(
            evidence.project_id,
            all(check.passed for check in checks),
            tuple(checks),
        )

    @staticmethod
    def liveness(*, process_alive: bool | None) -> LivenessReport:
        if process_alive is True:
            return LivenessReport(True, None, "process is alive")
        return LivenessReport(False, "process_unhealthy", "process liveness is unavailable")

    @staticmethod
    def _project_scope(
        evidence: ReadinessInput,
        requested_project_id: str | None,
    ) -> CheckResult:
        if requested_project_id is not None and requested_project_id != evidence.project_id:
            return CheckResult(
                "project_scope",
                False,
                ReadinessReason.PROJECT_SCOPE_MISMATCH,
                "evidence does not belong to the requested project",
            )
        return CheckResult("project_scope", True, None, "project scope is explicit")

    @staticmethod
    def _boolean_check(
        name: str,
        value: bool | None,
        reason: ReadinessReason,
        failed_message: str,
        passed_message: str,
    ) -> CheckResult:
        if value is True:
            return CheckResult(name, True, None, passed_message)
        return CheckResult(name, False, reason, failed_message)

    @staticmethod
    def _schema(evidence: ReadinessInput) -> CheckResult:
        if (
            evidence.schema_version is not None
            and evidence.expected_schema_version is not None
            and evidence.schema_version == evidence.expected_schema_version
        ):
            return CheckResult("schema", True, None, "schema version matches")
        return CheckResult(
            "schema",
            False,
            ReadinessReason.SCHEMA_VERSION_MISMATCH,
            "schema version evidence is missing or does not match",
        )

    @staticmethod
    def _capabilities(evidence: ReadinessInput) -> CheckResult:
        missing = [
            capability
            for capability in evidence.required_capabilities
            if capability not in evidence.capabilities
        ]
        if missing:
            return CheckResult(
                "capabilities",
                False,
                ReadinessReason.MISSING_CAPABILITY,
                "one or more required capabilities are absent",
            )
        if any(not evidence.capabilities[capability] for capability in evidence.required_capabilities):
            return CheckResult(
                "capabilities",
                False,
                ReadinessReason.CAPABILITY_UNHEALTHY,
                "one or more required capabilities are unhealthy",
            )
        return CheckResult("capabilities", True, None, "required capabilities are healthy")

    @staticmethod
    def _secrets(evidence: ReadinessInput) -> CheckResult:
        if not evidence.secret_refs:
            return CheckResult(
                "secret_references",
                False,
                ReadinessReason.MISSING_SECRET_REFERENCE,
                "required secret references are not declared",
            )
        if any(not reference.available for reference in evidence.secret_refs):
            return CheckResult(
                "secret_references",
                False,
                ReadinessReason.SECRET_REFERENCE_UNAVAILABLE,
                "one or more secret references are unavailable",
            )
        return CheckResult("secret_references", True, None, "secret references are available")

    @staticmethod
    def _threshold(
        name: str,
        value: float | None,
        limit: float | None,
        reason: ReadinessReason,
        failed_message: str,
    ) -> CheckResult:
        if value is not None and limit is not None and value <= limit:
            return CheckResult(name, True, None, f"{name} is within threshold")
        return CheckResult(name, False, reason, failed_message)

    @staticmethod
    def _backup(evidence: ReadinessInput) -> CheckResult:
        if evidence.backup_valid is not True or evidence.backup_age_seconds is None:
            return CheckResult(
                "backup",
                False,
                ReadinessReason.BACKUP_UNAVAILABLE,
                "backup evidence is missing or invalid",
            )
        if (
            evidence.backup_max_age_seconds is None
            or evidence.backup_age_seconds > evidence.backup_max_age_seconds
        ):
            return CheckResult(
                "backup",
                False,
                ReadinessReason.BACKUP_STALE,
                "latest verified backup is outside its allowed age",
            )
        return CheckResult("backup", True, None, "backup evidence is valid and fresh")

    @staticmethod
    def _emergency_brake(evidence: ReadinessInput) -> CheckResult:
        if evidence.emergency_brake_active is None:
            return CheckResult(
                "emergency_brake",
                False,
                ReadinessReason.METRIC_UNAVAILABLE,
                "emergency brake state is unavailable",
            )
        if evidence.emergency_brake_active:
            return CheckResult(
                "emergency_brake",
                False,
                ReadinessReason.EMERGENCY_BRAKE_ACTIVE,
                "emergency publish brake is active",
            )
        return CheckResult("emergency_brake", True, None, "emergency publish brake is not active")
