"""Local/fake project isolation, role boundaries, and quota guards.

This module is deliberately provider-neutral. It enforces project scope and
stable fail-closed decisions for tests without network, credentials, or
production side effects.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal


class Role(str, Enum):
    """Roles recognized by the local/fake policy matrix."""

    OPERATOR = "operator"
    REVIEWER = "reviewer"
    WORKER = "worker"
    AUDITOR = "auditor"
    PROJECT_ADMIN = "project_admin"


class AccessDeniedError(PermissionError):
    """Raised when a role or project scope is not authorized."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


class QuotaExceededError(AccessDeniedError):
    """Raised when a project quota would be exceeded."""


QuotaName = Literal[
    "concurrency",
    "artifact_bytes",
    "retention_seconds",
    "queue_depth",
]


@dataclass(frozen=True)
class ProjectPolicy:
    """Bounded per-project quotas for local/fake tests."""

    max_concurrency: int = 4
    max_artifact_bytes: int = 1_048_576
    max_retention_seconds: int = 86_400
    max_queue_depth: int = 32

    def __post_init__(self) -> None:
        for name in (
            "max_concurrency",
            "max_artifact_bytes",
            "max_retention_seconds",
            "max_queue_depth",
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class AuditRecord:
    """Safe audit information for one access or quota decision."""

    project_id: str
    actor_id: str
    role: str
    action: str
    allowed: bool
    reason_code: str

    def safe_dict(self) -> dict[str, object]:
        return {
            "project_id": self.project_id,
            "actor_id": self.actor_id,
            "role": self.role,
            "action": self.action,
            "allowed": self.allowed,
            "reason_code": self.reason_code,
        }


@dataclass
class _Usage:
    concurrency: int = 0
    artifact_bytes: int = 0
    retention_seconds: int = 0
    queue_depth: int = 0


_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.OPERATOR: frozenset({"read", "run", "enqueue", "reconcile"}),
    Role.REVIEWER: frozenset({"read", "review"}),
    Role.WORKER: frozenset({"read", "run", "enqueue", "report"}),
    Role.AUDITOR: frozenset({"read", "audit"}),
    Role.PROJECT_ADMIN: frozenset(
        {"read", "run", "enqueue", "reconcile", "review", "audit", "configure", "manage_roles"}
    ),
}


def role_allows(role: Role, action: str) -> bool:
    """Check the shared local project role matrix."""
    return action in _PERMISSIONS[role]


def _scope(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _role(value: Role | str) -> Role:
    if isinstance(value, Role):
        return value
    try:
        return Role(value)
    except (TypeError, ValueError) as error:
        raise ValueError("role is unknown") from error


_QUOTA_LIMITS: dict[QuotaName, str] = {
    "concurrency": "max_concurrency",
    "artifact_bytes": "max_artifact_bytes",
    "retention_seconds": "max_retention_seconds",
    "queue_depth": "max_queue_depth",
}


class ProjectAccessController:
    """Enforce project scope, role permissions, quotas, and safe audit records."""

    def __init__(self) -> None:
        self._policies: dict[str, ProjectPolicy] = {}
        self._usage: dict[str, _Usage] = {}
        self._audit: list[AuditRecord] = []

    def register_project(self, project_id: str, policy: ProjectPolicy | None = None) -> None:
        project = _scope(project_id, "project_id")
        self._policies[project] = policy or ProjectPolicy()
        self._usage.setdefault(project, _Usage())

    def authorize(
        self,
        project_id: str,
        *,
        actor_id: str,
        role: Role | str,
        action: str,
        target_project_id: str | None = None,
    ) -> None:
        project = _scope(project_id, "project_id")
        actor = _scope(actor_id, "actor_id")
        target = project if target_project_id is None else _scope(target_project_id, "target_project_id")
        parsed_role = _role(role)
        action_name = _scope(action, "action")
        if project not in self._policies:
            self._deny(project, actor, parsed_role, action_name, "unknown_project")
        if target != project:
            self._deny(project, actor, parsed_role, action_name, "cross_project_denied")
        if not role_allows(parsed_role, action_name):
            self._deny(project, actor, parsed_role, action_name, "role_denied")
        self._record(project, actor, parsed_role, action_name, True, "authorized")

    def reserve(
        self,
        project_id: str,
        quota: QuotaName,
        amount: int = 1,
        *,
        actor_id: str = "system",
        role: Role | str = Role.PROJECT_ADMIN,
    ) -> None:
        project = _scope(project_id, "project_id")
        actor = _scope(actor_id, "actor_id")
        parsed_role = _role(role)
        if project not in self._policies:
            self._deny(project, actor, parsed_role, f"quota:{quota}", "unknown_project")
        if quota not in _QUOTA_LIMITS:
            raise ValueError("quota is unknown")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive integer")
        usage = self._usage[project]
        current = getattr(usage, quota)
        limit = getattr(self._policies[project], _QUOTA_LIMITS[quota])
        if current + amount > limit:
            self._record(project, actor, parsed_role, f"quota:{quota}", False, "quota_exceeded")
            raise QuotaExceededError("quota_exceeded")
        setattr(usage, quota, current + amount)
        self._record(project, actor, parsed_role, f"quota:{quota}", True, "reserved")

    def release(
        self,
        project_id: str,
        quota: QuotaName,
        amount: int = 1,
    ) -> None:
        project = _scope(project_id, "project_id")
        if project not in self._policies:
            raise AccessDeniedError("unknown_project")
        if quota not in _QUOTA_LIMITS:
            raise ValueError("quota is unknown")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive integer")
        usage = self._usage[project]
        current = getattr(usage, quota)
        if amount > current:
            raise ValueError("release exceeds current usage")
        setattr(usage, quota, current - amount)

    def remaining(self, project_id: str, quota: QuotaName) -> int:
        project = _scope(project_id, "project_id")
        if project not in self._policies:
            raise AccessDeniedError("unknown_project")
        if quota not in _QUOTA_LIMITS:
            raise ValueError("quota is unknown")
        usage = getattr(self._usage[project], quota)
        limit = getattr(self._policies[project], _QUOTA_LIMITS[quota])
        return limit - usage

    def audit(self) -> tuple[AuditRecord, ...]:
        return tuple(self._audit)

    def _record(
        self,
        project: str,
        actor: str,
        role: Role,
        action: str,
        allowed: bool,
        reason_code: str,
    ) -> None:
        self._audit.append(
            AuditRecord(project, actor, role.value, action, allowed, reason_code)
        )

    def _deny(
        self,
        project: str,
        actor: str,
        role: Role,
        action: str,
        reason_code: str,
    ) -> None:
        self._record(project, actor, role, action, False, reason_code)
        if reason_code == "quota_exceeded":
            raise QuotaExceededError(reason_code)
        raise AccessDeniedError(reason_code)


@dataclass(frozen=True)
class LocalProjectQuotaView:
    """Read fixture quotas for a trusted, project-bound audit principal.

    Construct one view per local principal. The transport request supplies only
    the target project, never an identity or role. No quota is consumed.
    """

    access: ProjectAccessController
    project_id: str
    actor_id: str
    role: Role

    def remaining(self, target_project_id: str) -> dict[str, int]:
        project = _scope(target_project_id, "project_id")
        self.access.authorize(
            self.project_id,
            actor_id=self.actor_id,
            role=self.role,
            action="audit",
            target_project_id=project,
        )
        return {quota: self.access.remaining(project, quota) for quota in _QUOTA_LIMITS}
