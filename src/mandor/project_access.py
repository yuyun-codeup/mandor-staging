"""Local/fake project isolation, role boundaries, and quota guards.

This module is deliberately provider-neutral. It enforces project scope and
stable fail-closed decisions for tests without network, credentials, or
production side effects.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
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


class DurableProjectAccessController:
    """Persist project membership, quotas, and audit records in SQLite.

    This controller is deliberately local/provider-neutral. Every mutation is
    project-scoped and committed atomically. It stores only opaque identifiers
    and reason codes; callers must pass secret references, never credentials.
    """

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS project_policies (
        project_id TEXT PRIMARY KEY,
        max_concurrency INTEGER NOT NULL CHECK (max_concurrency >= 0),
        max_artifact_bytes INTEGER NOT NULL CHECK (max_artifact_bytes >= 0),
        max_retention_seconds INTEGER NOT NULL CHECK (max_retention_seconds >= 0),
        max_queue_depth INTEGER NOT NULL CHECK (max_queue_depth >= 0)
    );
    CREATE TABLE IF NOT EXISTS project_members (
        project_id TEXT NOT NULL REFERENCES project_policies(project_id) ON DELETE CASCADE,
        actor_id TEXT NOT NULL,
        role TEXT NOT NULL,
        PRIMARY KEY (project_id, actor_id),
        CHECK (length(actor_id) > 0)
    );
    CREATE TABLE IF NOT EXISTS project_usage (
        project_id TEXT PRIMARY KEY REFERENCES project_policies(project_id) ON DELETE CASCADE,
        concurrency INTEGER NOT NULL DEFAULT 0 CHECK (concurrency >= 0),
        artifact_bytes INTEGER NOT NULL DEFAULT 0 CHECK (artifact_bytes >= 0),
        retention_seconds INTEGER NOT NULL DEFAULT 0 CHECK (retention_seconds >= 0),
        queue_depth INTEGER NOT NULL DEFAULT 0 CHECK (queue_depth >= 0)
    );
    CREATE TABLE IF NOT EXISTS project_access_audit (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        role TEXT NOT NULL,
        action TEXT NOT NULL,
        allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
        reason_code TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """

    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.database)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.executescript(self._SCHEMA)
        self._connection.commit()

    def close(self) -> None:
        """Close the durable controller connection."""
        self._connection.close()

    def __enter__(self) -> "DurableProjectAccessController":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def scoped_storage_key(project_id: str, object_id: str) -> str:
        """Return a deterministic project-prefixed key for local storage."""
        project = _scope(project_id, "project_id")
        object_name = _scope(object_id, "object_id")
        if any(char in object_name for char in "/\0"):
            raise ValueError("object_id contains a forbidden path character")
        return f"{project}/{object_name}"

    @staticmethod
    def scoped_key_digest(project_id: str, object_id: str) -> str:
        """Return a non-reversible key for stores that cannot expose project IDs."""
        project = _scope(project_id, "project_id")
        object_name = _scope(object_id, "object_id")
        return hashlib.sha256(f"{project}\0{object_name}".encode()).hexdigest()

    def register_project(
        self,
        project_id: str,
        policy: ProjectPolicy | None = None,
        *,
        owner_actor_id: str | None = None,
    ) -> None:
        project = _scope(project_id, "project_id")
        selected = policy or ProjectPolicy()
        owner = None if owner_actor_id is None else _scope(owner_actor_id, "owner_actor_id")
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO project_policies(
                    project_id, max_concurrency, max_artifact_bytes,
                    max_retention_seconds, max_queue_depth
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    max_concurrency=excluded.max_concurrency,
                    max_artifact_bytes=excluded.max_artifact_bytes,
                    max_retention_seconds=excluded.max_retention_seconds,
                    max_queue_depth=excluded.max_queue_depth
                """,
                (
                    project,
                    selected.max_concurrency,
                    selected.max_artifact_bytes,
                    selected.max_retention_seconds,
                    selected.max_queue_depth,
                ),
            )
            self._connection.execute(
                "INSERT OR IGNORE INTO project_usage(project_id) VALUES (?)",
                (project,),
            )
            if owner is not None:
                self._connection.execute(
                    """
                    INSERT INTO project_members(project_id, actor_id, role)
                    VALUES (?, ?, ?)
                    ON CONFLICT(project_id, actor_id) DO UPDATE SET role=excluded.role
                    """,
                    (project, owner, Role.PROJECT_ADMIN.value),
                )

    def grant_role(
        self,
        project_id: str,
        actor_id: str,
        role: Role | str,
    ) -> None:
        project = _scope(project_id, "project_id")
        actor = _scope(actor_id, "actor_id")
        parsed = _role(role)
        self._require_project(project)
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO project_members(project_id, actor_id, role)
                VALUES (?, ?, ?)
                ON CONFLICT(project_id, actor_id) DO UPDATE SET role=excluded.role
                """,
                (project, actor, parsed.value),
            )

    def revoke_role(self, project_id: str, actor_id: str) -> None:
        project = _scope(project_id, "project_id")
        actor = _scope(actor_id, "actor_id")
        self._require_project(project)
        with self._connection:
            self._connection.execute(
                "DELETE FROM project_members WHERE project_id=? AND actor_id=?",
                (project, actor),
            )

    def authorize(
        self,
        project_id: str,
        *,
        actor_id: str,
        action: str,
        target_project_id: str | None = None,
    ) -> Role:
        project = _scope(project_id, "project_id")
        actor = _scope(actor_id, "actor_id")
        target = project if target_project_id is None else _scope(
            target_project_id, "target_project_id"
        )
        action_name = _scope(action, "action")
        self._require_project(project)
        row = self._connection.execute(
            "SELECT role FROM project_members WHERE project_id=? AND actor_id=?",
            (project, actor),
        ).fetchone()
        role = None if row is None else _role(row["role"])
        if target != project:
            self._audit(project, actor, role, action_name, False, "cross_project_denied")
            raise AccessDeniedError("cross_project_denied")
        if role is None:
            self._audit(project, actor, None, action_name, False, "actor_not_member")
            raise AccessDeniedError("actor_not_member")
        if not role_allows(role, action_name):
            self._audit(project, actor, role, action_name, False, "role_denied")
            raise AccessDeniedError("role_denied")
        self._audit(project, actor, role, action_name, True, "authorized")
        return role

    def reserve(
        self,
        project_id: str,
        quota: QuotaName,
        amount: int = 1,
        *,
        actor_id: str,
        action: str = "run",
    ) -> int:
        project = _scope(project_id, "project_id")
        actor = _scope(actor_id, "actor_id")
        if quota not in _QUOTA_LIMITS:
            raise ValueError("quota is unknown")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive integer")
        self.authorize(project, actor_id=actor, action=action)
        column = quota
        limit_column = _QUOTA_LIMITS[quota]
        with self._connection:
            row = self._connection.execute(
                f"""
                SELECT u.{column} AS current, p.{limit_column} AS limit_value
                FROM project_usage AS u
                JOIN project_policies AS p USING(project_id)
                WHERE u.project_id=?
                """,
                (project,),
            ).fetchone()
            if row is None:
                raise AccessDeniedError("unknown_project")
            if int(row["current"]) + amount > int(row["limit_value"]):
                # Commit the denial audit before raising; the surrounding write
                # transaction would otherwise roll it back with the exception.
                self._audit(
                    project, actor, self._member_role(project, actor),
                    f"quota:{quota}", False, "quota_exceeded"
                )
                self._connection.commit()
                raise QuotaExceededError("quota_exceeded")
            new_value = int(row["current"]) + amount
            self._connection.execute(
                f"UPDATE project_usage SET {column}=? WHERE project_id=?",
                (new_value, project),
            )
            self._audit(
                project, actor, self._member_role(project, actor),
                f"quota:{quota}", True, "reserved"
            )
            return int(row["limit_value"]) - new_value

    def release(self, project_id: str, quota: QuotaName, amount: int = 1) -> int:
        project = _scope(project_id, "project_id")
        if quota not in _QUOTA_LIMITS:
            raise ValueError("quota is unknown")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive integer")
        self._require_project(project)
        with self._connection:
            row = self._connection.execute(
                "SELECT " + quota + " AS current FROM project_usage WHERE project_id=?",
                (project,),
            ).fetchone()
            if row is None or int(row["current"]) < amount:
                raise ValueError("release exceeds current usage")
            new_value = int(row["current"]) - amount
            self._connection.execute(
                f"UPDATE project_usage SET {quota}=? WHERE project_id=?",
                (new_value, project),
            )
            limit = self._connection.execute(
                f"SELECT {_QUOTA_LIMITS[quota]} AS limit_value FROM project_policies WHERE project_id=?",
                (project,),
            ).fetchone()["limit_value"]
            return int(limit) - new_value

    def remaining(self, project_id: str, quota: QuotaName) -> int:
        project = _scope(project_id, "project_id")
        if quota not in _QUOTA_LIMITS:
            raise ValueError("quota is unknown")
        self._require_project(project)
        row = self._connection.execute(
            f"""
            SELECT p.{_QUOTA_LIMITS[quota]} - u.{quota} AS remaining
            FROM project_policies AS p JOIN project_usage AS u USING(project_id)
            WHERE p.project_id=?
            """,
            (project,),
        ).fetchone()
        if row is None:
            raise AccessDeniedError("unknown_project")
        return int(row["remaining"])

    def export_project(self, project_id: str) -> dict[str, object]:
        """Export only one project graph; neighboring projects are not included."""
        project = _scope(project_id, "project_id")
        self._require_project(project)
        policy = dict(self._connection.execute(
            "SELECT * FROM project_policies WHERE project_id=?", (project,)
        ).fetchone())
        usage = dict(self._connection.execute(
            "SELECT * FROM project_usage WHERE project_id=?", (project,)
        ).fetchone())
        members = [
            dict(row)
            for row in self._connection.execute(
                "SELECT actor_id, role FROM project_members WHERE project_id=? ORDER BY actor_id",
                (project,),
            )
        ]
        return {
            "schema_version": 1,
            "project_id": project,
            "policy": policy,
            "usage": usage,
            "members": members,
        }

    def restore_project(self, snapshot: dict[str, object]) -> None:
        """Restore one validated project snapshot without touching neighbors."""
        if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
            raise ValueError("unsupported project snapshot")
        project = _scope(snapshot.get("project_id"), "project_id")
        policy = snapshot.get("policy")
        usage = snapshot.get("usage")
        members = snapshot.get("members")
        if not isinstance(policy, dict) or not isinstance(usage, dict) or not isinstance(members, list):
            raise ValueError("malformed project snapshot")
        required_policy = {
            "project_id", "max_concurrency", "max_artifact_bytes",
            "max_retention_seconds", "max_queue_depth"
        }
        if set(policy) != required_policy or policy["project_id"] != project:
            raise ValueError("project snapshot scope mismatch")
        selected = ProjectPolicy(
            max_concurrency=int(policy["max_concurrency"]),
            max_artifact_bytes=int(policy["max_artifact_bytes"]),
            max_retention_seconds=int(policy["max_retention_seconds"]),
            max_queue_depth=int(policy["max_queue_depth"]),
        )
        values = {name: int(usage.get(name, 0)) for name in _QUOTA_LIMITS}
        if any(value < 0 for value in values.values()):
            raise ValueError("project usage must be non-negative")
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO project_policies VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    max_concurrency=excluded.max_concurrency,
                    max_artifact_bytes=excluded.max_artifact_bytes,
                    max_retention_seconds=excluded.max_retention_seconds,
                    max_queue_depth=excluded.max_queue_depth
                """,
                (
                    project, selected.max_concurrency, selected.max_artifact_bytes,
                    selected.max_retention_seconds, selected.max_queue_depth
                ),
            )
            self._connection.execute(
                """
                INSERT INTO project_usage(project_id, concurrency, artifact_bytes,
                    retention_seconds, queue_depth)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    concurrency=excluded.concurrency,
                    artifact_bytes=excluded.artifact_bytes,
                    retention_seconds=excluded.retention_seconds,
                    queue_depth=excluded.queue_depth
                """,
                (project, values["concurrency"], values["artifact_bytes"],
                 values["retention_seconds"], values["queue_depth"]),
            )
            self._connection.execute(
                "DELETE FROM project_members WHERE project_id=?", (project,)
            )
            for member in members:
                if not isinstance(member, dict):
                    raise ValueError("malformed project member")
                actor = _scope(member.get("actor_id"), "actor_id")
                role = _role(member.get("role"))
                self._connection.execute(
                    "INSERT INTO project_members(project_id, actor_id, role) VALUES (?, ?, ?)",
                    (project, actor, role.value),
                )

    def audit(self, project_id: str | None = None) -> tuple[AuditRecord, ...]:
        query = (
            "SELECT project_id, actor_id, role, action, allowed, reason_code "
            "FROM project_access_audit"
        )
        params: tuple[object, ...] = ()
        if project_id is not None:
            project = _scope(project_id, "project_id")
            query += " WHERE project_id=?"
            params = (project,)
        query += " ORDER BY audit_id"
        return tuple(
            AuditRecord(
                row["project_id"], row["actor_id"], row["role"],
                row["action"], bool(row["allowed"]), row["reason_code"]
            )
            for row in self._connection.execute(query, params)
        )

    def _require_project(self, project_id: str) -> None:
        if self._connection.execute(
            "SELECT 1 FROM project_policies WHERE project_id=?", (project_id,)
        ).fetchone() is None:
            raise AccessDeniedError("unknown_project")

    def _member_role(self, project_id: str, actor_id: str) -> Role:
        row = self._connection.execute(
            "SELECT role FROM project_members WHERE project_id=? AND actor_id=?",
            (project_id, actor_id),
        ).fetchone()
        if row is None:
            raise AccessDeniedError("actor_not_member")
        return _role(row["role"])

    def _audit(
        self,
        project_id: str,
        actor_id: str,
        role: Role | None,
        action: str,
        allowed: bool,
        reason_code: str,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO project_access_audit(
                project_id, actor_id, role, action, allowed, reason_code
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                project_id, actor_id, role.value if role is not None else "unknown",
                action, int(allowed), reason_code,
            ),
        )
