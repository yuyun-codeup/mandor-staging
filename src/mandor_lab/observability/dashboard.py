"""Optional local operator projection. This module never opens a provider or writes canonical state."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.observability.redaction import redact
from mandor_lab.project_access import AccessDeniedError, ProjectAccessController, Role

_MAX_ROWS = 64
_SAFE_ID = re.compile(r"^[a-zA-Z0-9_.:-]{1,80}$")
_HEAD = re.compile(r"^[0-9a-f]{40}$")
_TIMELINE = frozenset({
    "attempt.scheduled", "attempt.transition", "review.requested", "review.recorded",
    "publish.requested", "publish.target_drift", "recovery.recorded",
})
_ATTEMPT_STATES = frozenset(state.value for state in AttemptState)
_REASONS = frozenset({"target_drift", "artifact_missing", "artifact_corrupt", "attempt_expired", "retry_exhausted", "unknown_outcome"})


def _json(raw: str, default: Any) -> Any:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _optional_id(value: object, prefix: str = "") -> str | None:
    if isinstance(value, str) and value.startswith(prefix) and _SAFE_ID.fullmatch(value):
        return value
    return None


def _head(value: object) -> str | None:
    return value if isinstance(value, str) and _HEAD.fullmatch(value) else None


def _instant(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.utcoffset() is None:
        raise ValueError("operator snapshot timestamp must include a UTC offset")
    return moment.astimezone(UTC)


def _lease_status(expiry: str | None, now: str) -> str:
    if expiry is None:
        return "missing"
    try:
        return "stale" if _instant(expiry) <= _instant(now) else "active"
    except (TypeError, ValueError):
        return "unavailable"


def _attempt_state(value: object) -> str | None:
    return value if isinstance(value, str) and value in _ATTEMPT_STATES else None


def _reason(value: str) -> str:
    return value if value in _REASONS else "details_withheld"


@dataclass(frozen=True)
class OperatorDashboardView:
    """Bound to a trusted caller and project by the transport composition root."""

    connection: sqlite3.Connection
    controller: ProjectAccessController
    project_id: str
    actor_id: str
    role: Role
    now: str

    def _allowed(self, action: str, project: str) -> bool:
        try:
            self.controller.authorize(
                self.project_id, actor_id=self.actor_id, role=self.role, action=action,
                target_project_id=project,
            )
        except AccessDeniedError:
            return False
        return True

    def _rows(self, sql: str, *args: str | int) -> list[dict[str, Any]]:
        rows = self.connection.execute(sql + " LIMIT ?", (*args, _MAX_ROWS + 1)).fetchall()
        if len(rows) > _MAX_ROWS:
            raise ValueError("operator snapshot exceeds local bound")
        return [dict(row) for row in rows]

    def read(self, project: object) -> dict[str, Any]:
        if not isinstance(project, str) or not project.strip() or not self._allowed("read", project):
            raise DomainError(ErrorCode.FORBIDDEN, "Operator dashboard unavailable")
        projects = self._rows("SELECT name FROM projects WHERE project_id = ?", project)
        if not projects:
            raise DomainError(ErrorCode.FORBIDDEN, "Operator dashboard unavailable")
        tasks = self._rows(
            "SELECT task_id, title, state, version FROM tasks WHERE project_id = ? ORDER BY task_id",
            project,
        )
        runs = self._rows(
            "SELECT run_id, task_id, state, workflow_id, created_at FROM runs "
            "WHERE project_id = ? ORDER BY run_id DESC", project,
        )
        steps = self._rows(
            "SELECT step_id, run_id, kind, state, version FROM steps "
            "WHERE project_id = ? ORDER BY step_id", project,
        )
        attempts = self._rows(
            "SELECT a.attempt_id, a.run_id, a.step_id, a.state, a.version, "
            "a.fencing_token AS fence_generation, l.expires_at AS lease_expires_at "
            "FROM attempts a LEFT JOIN leases l "
            "ON a.lease_id = l.lease_id AND a.project_id = l.project_id "
            "AND l.resource_type = 'attempt' AND l.resource_id = a.attempt_id "
            "WHERE a.project_id = ? ORDER BY a.attempt_id", project,
        )
        for item in attempts:
            item["lease_status"] = _lease_status(item["lease_expires_at"], self.now)
            if item["lease_status"] == "unavailable":
                item["lease_expires_at"] = None
        jobs = self._rows(
            "SELECT kind, state FROM jobs WHERE project_id = ? ORDER BY job_id", project,
        )
        recovery = self._rows(
            "SELECT resource_type, resource_id, state, reason FROM recovery_records "
            "WHERE project_id = ? ORDER BY updated_at, recovery_id", project,
        )
        for item in recovery:
            item["reason"] = _reason(item["reason"])
        review = self._reviews(project)
        operations = self._rows(
            "SELECT publish_operation_id, task_id, state, reviewed_head, observed_target_head "
            "FROM publish_operations WHERE project_id = ? ORDER BY publish_operation_id", project,
        )
        drift = {
            row["resource_id"] for row in recovery
            if row["resource_type"] == "publish_operation" and row["reason"] == "target_drift"
        }
        for row in operations:
            row["reviewed_head"] = _head(row["reviewed_head"])
            row["observed_target_head"] = _head(row["observed_target_head"])
            row["target_drift"] = row["publish_operation_id"] in drift
        signals = self._signals(project)
        return {
            "project": project,
            "name": redact(projects[0]["name"]),
            "role": self.role.value,
            "as_of": self.now,
            "overview": {
                "health": signals.get("health", "unavailable"), "slo": signals.get("slo"),
                "queue": {state: sum(job["state"] == state for job in jobs)
                          for state in ("pending", "retry", "unknown")},
                "active_runs": sum(row["state"] == "running" for row in runs),
                "unknown": sum(row["state"] == "unknown" for row in attempts),
                "dead_letters": len(signals["dead_letters"]),
            },
            "tasks": redact(tasks),
            "runs": redact(runs),
            "steps": redact(steps),
            "attempts": redact(attempts),
            "recovery": redact(recovery),
            "gates": review["gates"],
            "reviews": review["reviews"],
            "publishes": redact(operations),
            "emergency_brake": signals.get("emergency_brake", "unavailable"),
            "log": signals["log"],
            "audit_allowed": signals["audit_allowed"],
            "outbox": signals["outbox"],
            "dead_letters": signals["dead_letters"],
        }

    def _reviews(self, project: str) -> dict[str, Any]:
        gates = self._rows(
            "SELECT gate_id, run_id, step_id, state, required_role, required_artifacts_json "
            "FROM gates WHERE project_id = ? ORDER BY gate_id", project,
        )
        for gate in gates:
            required = {
                item for item in _json(gate.pop("required_artifacts_json"), [])
                if _optional_id(item)
            }
            # An artifact has no durable visibility class here. Do not expose its
            # ID, digest, path, payload, link, or even presence to this dashboard.
            gate["evidence_required"] = bool(required)
            gate["evidence_visibility"] = "withheld" if required else "none_required"
        reviews = self._rows(
            "SELECT review_id, run_id, step_id, decision, created_at FROM reviews "
            "WHERE project_id = ? ORDER BY created_at, review_id", project,
        )
        return {"gates": redact(gates), "reviews": redact(reviews)}

    def _signals(self, project: str) -> dict[str, Any]:
        outbox = self._rows(
            "SELECT event_id, event_type, created_at, published_at, attempts FROM outbox_events "
            "WHERE project_id = ? ORDER BY created_at, event_id", project,
        )
        log = self._rows(
            "SELECT audit_id, action, occurred_at, payload_json FROM audit_records "
            "WHERE project_id = ? ORDER BY occurred_at, audit_id", project,
        )
        audit_allowed = self._allowed("audit", project)
        public_log: list[dict[str, Any]] = []
        signals: dict[str, Any] = {}
        for event in log:
            payload: Mapping[str, Any] = _json(event.pop("payload_json"), {})
            action = event["action"]
            if action == "operator.health.observed" and payload.get("status") in ("ok", "degraded"):
                signals["health"] = payload["status"]
            if action == "publish.emergency_brake.observed" and payload.get("status") in ("engaged", "disengaged"):
                signals["emergency_brake"] = payload["status"]
            if action == "operator.slo.observed":
                p95, budget = payload.get("p95_ms"), payload.get("budget_ms")
                if type(p95) is int and type(budget) is int and 0 <= p95 <= 60000 and 0 < budget <= 60000:
                    signals["slo"] = {"p95_ms": p95, "budget_ms": budget, "observed_at": event["occurred_at"]}
            if audit_allowed or action in _TIMELINE:
                public_log.append(redact({
                    **event,
                    "run_id": _optional_id(payload.get("run_id"), "run_"),
                    "attempt_id": _optional_id(payload.get("attempt_id"), "att_"),
                    "correlation_id": _optional_id(payload.get("correlation_id"), "corr_"),
                    "causation_id": _optional_id(payload.get("causation_id"), "cause_"),
                    "from_state": _attempt_state(payload.get("from_state")),
                    "to_state": _attempt_state(payload.get("to_state")),
                    "timeline": action in _TIMELINE,
                }))
        dead_letters = self._rows(
            "SELECT dead_letter_id, job_id, reason, created_at FROM dead_letters "
            "WHERE project_id = ? ORDER BY created_at, dead_letter_id", project,
        )
        for row in dead_letters:
            row["reason"] = _reason(row["reason"])
        return {
            **signals, "audit_allowed": audit_allowed, "log": public_log,
            "outbox": redact(outbox), "dead_letters": redact(dead_letters),
        }
