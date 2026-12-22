"""Project-scoped, read-only projections for the local operator dashboard.

Only reviewed enums, integers, normalized timestamps and session-scoped handles
are permitted on the wire. No project/request/actor identifiers, free text,
raw configuration, audit payloads, targets, artifact links or secrets.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mandor.dashboard.attachments import Attachments
from mandor.domain.states import (
    AttemptState,
    GateState,
    PublishState,
    RunState,
    StepState,
    TaskState,
)
from mandor.project_access import Role, role_allows
from mandor.storage.sqlite import MIGRATIONS


class Denied(Exception):
    """The bound scope does not have access to this view."""


class Unavailable(Exception):
    """No compatible read source exists for this view."""


class InvalidQuery(Exception):
    """An unknown or out-of-range selector was supplied."""


class Missing(Exception):
    """The requested record is no longer visible."""


@dataclass(frozen=True)
class Field:
    title: str
    expr: str
    kind: str
    to: tuple[str, ...] = ()


@dataclass(frozen=True)
class View:
    label: str
    source: str
    key: str
    state: str
    states: tuple[str, ...]
    fields: tuple[Field, ...] = ()
    action: str = "read"


def enum(title: str, expr: str, *allowed: str) -> Field:
    return Field(title, expr, "enum", allowed)


def link(title: str, expr: str, view: str) -> Field:
    return Field(title, expr, "link", (view,))


def number(title: str, expr: str) -> Field:
    return Field(title, expr, "number")


def instant(title: str, expr: str) -> Field:
    return Field(title, expr, "instant")


_V = number("Revision", "v.version")
_C = instant("Created", "v.created_at")
_RUN = link("Run", "v.run_id", "runs")
_STEP = link("Step", "v.step_id", "steps")
_TASK = link("Task", "v.task_id", "tasks")
_ROLE = tuple(role.value for role in Role)
_REASON = (
    "target_drift",
    "artifact_missing",
    "artifact_corrupt",
    "attempt_expired",
    "retry_exhausted",
    "unknown_outcome",
    "lease_expired",
)
_AUDIT = (
    "attempt.scheduled",
    "attempt.transition",
    "review.requested",
    "review.recorded",
    "publish.requested",
    "publish.target_drift",
    "recovery.recorded",
    "operator.health.observed",
    "operator.slo.observed",
    "publish.emergency_brake.observed",
)
# These SQL fragments are code constants, never request parameters. Each
# relation exposes a project_id and is scoped again in the enclosing query.
_VIEWS: dict[str, View] = {
    "tasks": View("Tasks", "tasks", "v.task_id", "v.state", tuple(TaskState), (_V, _C)),
    "runs": View(
        "Runs",
        "runs",
        "v.run_id",
        "v.state",
        tuple(RunState),
        (
            _TASK,
            link("Workflow pin", "json_array(v.workflow_id,v.workflow_version)", "workflows"),
            link("Configuration", "NULLIF(v.config_revision_id,'default')", "config"),
            _V,
            _C,
        ),
    ),
    "steps": View(
        "Steps",
        "steps",
        "v.step_id",
        "v.state",
        tuple(StepState),
        (
            _RUN,
            enum(
                "Step kind",
                "v.kind",
                "execute",
                "review",
                "implementation",
                "approval",
                "plan",
                "specify",
                "tasks",
                "implement",
                "check",
            ),
            enum("Role", "v.role", *_ROLE),
            _V,
        ),
    ),
    "attempts": View(
        "Attempts",
        "attempts",
        "v.attempt_id",
        "v.state",
        tuple(AttemptState),
        (_RUN, _STEP, number("Fence generation", "v.fencing_token"), _V),
    ),
    "recovery": View(
        "Recovery",
        "recovery_records",
        "v.recovery_id",
        "v.state",
        (
            "pending",
            "recorded",
            "required",
            "reconciling",
            "resolved",
            "blocked",
            "unknown",
            "abandoned",
            "failed",
        ),
        (enum("Reason", "v.reason", *_REASON), instant("Updated", "v.updated_at")),
    ),
    "gates": View(
        "Approval gates",
        "gates",
        "v.gate_id",
        "v.state",
        tuple(GateState),
        (_RUN, _STEP, enum("Required role", "v.required_role", *_ROLE), _V),
    ),
    "reviews": View(
        "Reviews",
        "reviews",
        "v.review_id",
        "v.decision",
        ("approved", "rejected", "approve", "reject", "changes_requested", "pending"),
        (_RUN, _STEP, _C),
    ),
    "publishes": View(
        "Publish status",
        "publish_operations",
        "v.publish_operation_id",
        "v.state",
        tuple(PublishState),
        (_TASK, _V),
    ),
    "audit": View(
        "Audit trail",
        "audit_records",
        "v.audit_id",
        "'recorded'",
        ("recorded",),
        (enum("Event", "v.action", *_AUDIT), instant("Recorded", "v.occurred_at")),
        "audit",
    ),
    "outbox": View(
        "Outbox",
        "outbox_events",
        "v.event_id",
        "CASE WHEN v.published_at IS NULL THEN 'pending' ELSE 'delivered' END",
        ("pending", "delivered"),
        (number("Delivery attempts", "v.attempts"), _C, instant("Published", "v.published_at")),
    ),
    "deadletters": View(
        "Dead letters",
        "dead_letters",
        "v.dead_letter_id",
        "'quarantined'",
        ("quarantined",),
        (enum("Reason", "v.reason", *_REASON), _C),
    ),
    "workflows": View(
        "Workflow pins",
        "(SELECT project_id,workflow_id,workflow_version,COUNT(*) AS uses FROM runs "
        "WHERE project_id=:p GROUP BY project_id,workflow_id,workflow_version)",
        "json_array(v.workflow_id,v.workflow_version)",
        "'pinned'",
        ("pinned",),
        (
            number("Runs using this pin", "v.uses"),
            enum(
                "Catalog workflow",
                "v.workflow_id",
                "standard",
                "feature",
                "bugfix",
                "release",
                "incident",
                "spec-kit",
                "specify",
            ),
        ),
    ),
    "config": View(
        "Configuration",
        "project_config_revisions",
        "v.revision_id",
        "CASE WHEN EXISTS (SELECT 1 FROM project_config_active a WHERE a.project_id=v.project_id "
        "AND a.revision_id=v.revision_id) THEN 'active' WHEN v.was_active=1 THEN 'retired' ELSE 'draft' END",
        ("active", "retired", "draft"),
        (_V, _C),
    ),
}

RELATED = {
    "runs": {"tasks": "task_id"},
    "steps": {"runs": "run_id"},
    "attempts": {"runs": "run_id", "steps": "step_id"},
    "gates": {"runs": "run_id", "steps": "step_id"},
    "reviews": {"runs": "run_id", "steps": "step_id"},
    "publishes": {"tasks": "task_id"},
}
PAGE_SIZE = 12
_UNAVAILABLE = "unavailable"
_HANDLE = re.compile(r"[a-f0-9]{24}")
_COUNT_CAP = 1_000_000_000


def _wire_time(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Dashboard:
    database: Path
    project: str
    role: Role
    key: bytes
    attachments: Attachments = field(default_factory=Attachments)

    def __post_init__(self) -> None:
        if not self.project.strip() or len(self.project) > 256 or len(self.key) < 32:
            raise ValueError("Invalid dashboard binding")
        if not isinstance(self.role, Role):
            raise TypeError("Invalid dashboard role")

    def _alias(self, view: str, raw: object) -> str | None:
        if not isinstance(raw, str) or not raw or len(raw) > 4096:
            return None
        message = f"{self.project}\0{view}\0{raw}".encode()
        return hmac.new(self.key, message, hashlib.sha256).hexdigest()[:24]

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        # This is an explicitly selected, trusted local Mandor database, not
        # an uploaded database or a network URI. Never invoke migrations.
        if (
            not self.database.is_absolute()
            or self.database.is_symlink()
            or not self.database.is_file()
        ):
            raise Unavailable
        con = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=0.35)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            con.create_function("dashboard_ref", 2, self._alias)
            deadline = time.monotonic() + 2.0
            con.set_progress_handler(lambda: int(time.monotonic() > deadline), 2500)
            con.execute("BEGIN")
            tables = {
                "projects",
                "schema_migrations",
                "tasks",
                "runs",
                "steps",
                "attempts",
                "gates",
                "reviews",
                "publish_operations",
                "recovery_records",
                "outbox_events",
                "audit_records",
                "dead_letters",
                "project_config_revisions",
                "project_config_active",
            }
            seen = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM main.sqlite_schema WHERE type='table' AND rootpage>0"
                )
            }
            if not tables.issubset(seen):
                raise Unavailable
            if tuple(
                r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")
            ) != tuple(v for v, _ in MIGRATIONS):
                raise Unavailable
            if not con.execute(
                "SELECT 1 FROM projects WHERE project_id=?", (self.project,)
            ).fetchone():
                raise Denied
            yield con
        finally:
            con.close()

    def _view(self, name: str) -> View:
        if name not in _VIEWS:
            raise InvalidQuery
        view = _VIEWS[name]
        if not role_allows(self.role, view.action):
            raise Denied
        return view

    def overview(self) -> dict:
        if not role_allows(self.role, "read"):
            raise Denied
        with self._connection() as con:
            cards = []
            for name, v in _VIEWS.items():
                allowed = role_allows(self.role, v.action)
                count = None
                if allowed:
                    count = con.execute(
                        f"SELECT COUNT(*) FROM {v.source} v WHERE v.project_id=:p",
                        {"p": self.project},
                    ).fetchone()[0]
                cards.append({"id": name, "label": v.label, "allowed": allowed, "count": count})
            row = con.execute(
                "SELECT CASE WHEN json_valid(payload_json) THEN json_extract(payload_json,'$.status') END, "
                "occurred_at FROM audit_records WHERE project_id=? AND action='operator.health.observed' "
                "ORDER BY occurred_at DESC, audit_id DESC LIMIT 1",
                (self.project,),
            ).fetchone()
            health = None
            if row and row[0] in ("ok", "degraded") and (observed := _wire_time(row[1])):
                health = {"state": row[0], "observed_at": observed}
            # A successful scoped read is a storage signal, never provider health or release readiness.
            return {
                "schema": 1,
                "mode": "local_read_only",
                "role": self.role.value,
                "as_of": _now(),
                "storage": "readable",
                "provider": "disabled",
                "release": "not_authorized",
                "plugins": self.attachments.plugins(self.project, self.role),
                "health_observation": health,
                "views": cards,
            }

    def _field(self, field: Field, value: object) -> dict:
        if field.kind == "enum":
            result = value if value in field.to else None
        elif field.kind == "number":
            result = value if type(value) is int and 0 <= value <= _COUNT_CAP else None
        elif field.kind == "instant":
            result = _wire_time(value)
        else:
            alias = self._alias(field.to[0], value)
            return {"label": field.title, "view": field.to[0], "value": alias}
        return {"label": field.title, "value": result}

    def records(
        self, name: str, *, page: int = 0, status: str = "", ref: str = "", parent: str = ""
    ) -> dict:
        v = self._view(name)
        if (
            type(page) is not int
            or not 0 <= page <= 100_000
            or (status and status not in (*v.states, _UNAVAILABLE))
        ):
            raise InvalidQuery
        if ref and (not _HANDLE.fullmatch(ref) or page or status or parent):
            raise InvalidQuery
        params = {
            "p": self.project,
            "kind": name,
            "status": status,
            "ref": ref,
            "size": 1 if ref else PAGE_SIZE + 1,
            "offset": page * PAGE_SIZE,
        }
        params.update({f"s{i}": str(value) for i, value in enumerate(v.states)})
        markers = ",".join(f":s{i}" for i in range(len(v.states)))
        normalized = f"CASE WHEN {v.state} IN ({markers}) THEN {v.state} ELSE 'unavailable' END"
        conditions = ["v.project_id=:p"]
        if parent:
            parent_view, sep, parent_ref = parent.partition(":")
            column = RELATED.get(name, {}).get(parent_view)
            if not sep or not column or not _HANDLE.fullmatch(parent_ref):
                raise InvalidQuery
            self._view(parent_view)
            params.update({"pv": parent_view, "pr": parent_ref})
            conditions.append(f"dashboard_ref(:pv,v.{column})=:pr")
        if status:
            conditions.append(f"({normalized})=:status")
        if ref:
            conditions.append(f"dashboard_ref(:kind,{v.key})=:ref")
        extras = "".join(f", {f.expr} AS c{i}" for i, f in enumerate(v.fields)) if ref else ""
        if ref and name == "runs":
            extras += ", v.run_id AS local_run_id"
        sql = (
            f"SELECT dashboard_ref(:kind,{v.key}) AS ref, {normalized} AS state {extras} "
            f"FROM {v.source} v WHERE {' AND '.join(conditions)} ORDER BY {v.key} LIMIT :size OFFSET :offset"
        )
        with self._connection() as con:
            source = con.execute(sql, params).fetchall()
        rows = []
        for row in source[:PAGE_SIZE]:
            if not row["ref"]:
                raise Unavailable
            entry = {"ref": row["ref"], "state": row["state"]}
            if ref:
                entry["fields"] = [self._field(f, row[f"c{i}"]) for i, f in enumerate(v.fields)]
            if ref and name == "runs":
                entry["specify"] = self.attachments.specify(
                    self.project, self.role, row["local_run_id"]
                )
            rows.append(entry)
        if ref and not rows:
            raise Missing
        return {
            "schema": 1,
            "view": name,
            "states": [*v.states, _UNAVAILABLE],
            "items": rows,
            "page": page,
            "has_next": len(source) > PAGE_SIZE,
            "as_of": _now(),
        }
