"""Opt-in durable project-quota commands for the local application boundary."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability import AuditLog
from mandor_lab.project_access import (
    _QUOTA_LIMITS,
    AccessDeniedError,
    ProjectPolicy,
    Role,
    role_allows,
)
from mandor_lab.storage.sqlite import SQLiteStore

_MAX_INTEGER = 2**63 - 1
_OPAQUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_POLICY_FIELDS = frozenset(_QUOTA_LIMITS.values())
_ACTIONS = {"configure_project_quota": "configure", "reserve_project_quota": "reserve"}
_ACCEPTED = {"configured", "reserved"}


def _opaque(value: object, field: str) -> str:
    if type(value) is not str or _OPAQUE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a bounded opaque identifier")
    return value


def _integer(value: object, *, minimum: int) -> int:
    if type(value) is not int or not minimum <= value <= _MAX_INTEGER:
        raise ValueError("quota value must be an integer within the supported range")
    return value


def _fingerprint(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class DurableProjectQuota:
    """Bind commands and audit reads to a trusted local fixture principal."""

    store: SQLiteStore
    project_id: str
    actor_id: str
    role: Role

    def __post_init__(self) -> None:
        _opaque(self.project_id, "bound project")
        _opaque(self.actor_id, "bound actor")
        if not isinstance(self.role, Role):
            raise ValueError("bound role must come from the project role matrix")

    def command(self, name: str, payload: Mapping[str, object]) -> dict[str, object]:
        action = _ACTIONS.get(name)
        if action is None:
            raise ValueError("unsupported project quota command")
        common = {"project_id", "idempotency_key"}
        if action == "configure":
            if set(payload) != common | {"policy"}:
                raise ValueError("configure requires exactly project_id, idempotency_key and policy")
            policy = payload["policy"]
            if not isinstance(policy, Mapping) or set(policy) != _POLICY_FIELDS:
                raise ValueError("policy must include exactly the four supported limits")
            values = {name: _integer(value, minimum=0) for name, value in policy.items()}
            policy_spec = ProjectPolicy(**values)
            permission = "configure"
            details = values
        else:
            if set(payload) != common | {"quota", "amount"}:
                raise ValueError("reserve requires exactly project_id, idempotency_key, quota and amount")
            quota = payload["quota"]
            if type(quota) is not str or quota not in _QUOTA_LIMITS:
                raise ValueError("quota is unknown")
            amount = _integer(payload["amount"], minimum=1)
            permission = "enqueue" if quota == "queue_depth" else "run"
            details = {"quota": quota, "amount": amount}
        project = _opaque(payload["project_id"], "project_id")
        key = _fingerprint(_opaque(payload["idempotency_key"], "idempotency_key"))
        request = _fingerprint([action, self._principal(), self.role.value, details])

        replayed = False
        with self.store.transaction(immediate=True) as con:
            if not self._exists(con):
                decision = "unknown_project"
            elif project != self.project_id:
                decision = "cross_project_denied"
                self._audit(con, action, decision)
            elif not role_allows(self.role, permission):
                decision = "role_denied"
                self._audit(con, action, decision)
            else:
                existing = con.execute(
                    """
                    SELECT request_fingerprint, decision FROM project_quota_receipts
                    WHERE project_id = ? AND key_fingerprint = ?
                    """,
                    (self.project_id, key),
                ).fetchone()
                if existing is None:
                    if action == "configure":
                        decision = self._configure(con, policy_spec)
                    else:
                        decision = self._reserve(con, quota, amount)
                    con.execute(
                        """
                        INSERT INTO project_quota_receipts
                            (project_id, key_fingerprint, request_fingerprint, decision)
                        VALUES (?, ?, ?, ?)
                        """,
                        (self.project_id, key, request, decision),
                    )
                    self._audit(con, action, decision)
                elif existing["request_fingerprint"] == request:
                    decision, replayed = existing["decision"], True
                else:
                    decision = "idempotency_conflict"
                    audit_id = "project-quota-conflict:" + _fingerprint([self.project_id, key, request])
                    if con.execute("SELECT 1 FROM audit_records WHERE audit_id = ?", (audit_id,)).fetchone() is None:
                        self._audit(con, action, decision, audit_id=audit_id)
        # In-scope decisions and their audit must have committed before an error
        # is returned. Exceptions before commit leave neither usage nor receipt.
        if decision not in _ACCEPTED:
            if decision in {"quota_exceeded", "policy_below_usage", "idempotency_conflict"}:
                raise DomainError(
                    ErrorCode.CONFLICT, "Project quota request conflicts with policy or receipt",
                    details={"reason_code": decision},
                )
            raise DomainError(ErrorCode.FORBIDDEN, "Project quota command unavailable")
        return {"status": decision, "replayed": replayed}

    def remaining(self, target_project_id: str) -> dict[str, int]:
        project = _opaque(target_project_id, "project_id")
        result = None
        with self.store.transaction(immediate=True) as con:
            if not self._exists(con):
                reason = "unknown_project"
            else:
                if project != self.project_id:
                    reason = "cross_project_denied"
                elif not role_allows(self.role, "audit"):
                    reason = "role_denied"
                else:
                    policy = self._policy(con)
                    if policy is None:
                        reason = "policy_unconfigured"
                    else:
                        usage = self._usage(con)
                        result = {quota: policy[field] - usage.get(quota, 0)
                                  for quota, field in _QUOTA_LIMITS.items()}
                        reason = "authorized"
                self._audit(con, "audit", reason)
        if result is None:
            raise AccessDeniedError(reason)
        return result

    def _exists(self, con) -> bool:
        return con.execute("SELECT 1 FROM projects WHERE project_id = ?", (self.project_id,)).fetchone() is not None

    def _principal(self) -> str:
        # Keep raw actor and request keys out of this fixture's persisted evidence.
        return "quota-actor:" + _fingerprint([self.project_id, self.actor_id])

    def _audit(self, con, action: str, decision: str, *, audit_id: str | None = None) -> None:
        AuditLog().append(
            con, audit_id=audit_id or f"project-quota:{uuid4().hex}", project_id=self.project_id,
            actor_id=self._principal(), action=f"project_quota.{action}",
            payload={"allowed": decision in _ACCEPTED | {"authorized"}, "reason_code": decision},
        )

    def _policy(self, con):
        return con.execute(
            "SELECT * FROM project_quota_policies WHERE project_id = ?", (self.project_id,)
        ).fetchone()

    def _usage(self, con) -> dict[str, int]:
        return dict(con.execute(
            "SELECT quota, used FROM project_quota_usage WHERE project_id = ?", (self.project_id,)
        ).fetchall())

    def _configure(self, con, policy: ProjectPolicy) -> str:
        if any(used > getattr(policy, _QUOTA_LIMITS[quota]) for quota, used in self._usage(con).items()):
            return "policy_below_usage"
        con.execute(
            """
            INSERT INTO project_quota_policies
                (project_id, max_concurrency, max_artifact_bytes, max_retention_seconds, max_queue_depth)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                max_concurrency=excluded.max_concurrency,
                max_artifact_bytes=excluded.max_artifact_bytes,
                max_retention_seconds=excluded.max_retention_seconds,
                max_queue_depth=excluded.max_queue_depth
            """,
            (self.project_id, policy.max_concurrency, policy.max_artifact_bytes,
             policy.max_retention_seconds, policy.max_queue_depth),
        )
        return "configured"

    def _reserve(self, con, quota: str, amount: int) -> str:
        policy = self._policy(con)
        if policy is None:
            return "policy_unconfigured"
        # Compare in Python before sqlite arithmetic can coerce overflowing values.
        current = self._usage(con).get(quota, 0)
        if amount > policy[_QUOTA_LIMITS[quota]] - current:
            return "quota_exceeded"
        con.execute(
            """
            INSERT INTO project_quota_usage(project_id, quota, used)
            VALUES (?, ?, ?)
            ON CONFLICT(project_id, quota) DO UPDATE SET used=excluded.used
            """,
            (self.project_id, quota, current + amount),
        )
        return "reserved"
