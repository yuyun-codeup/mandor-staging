"""Canonical read models for operator visibility.

Queries are deliberately separate from command handlers.  They only read
project-scoped canonical tables and redact payloads before returning data.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from mandor_lab.observability.redaction import redact


@dataclass(frozen=True)
class HealthSnapshot:
    status: str
    project_id: str | None
    counts: Mapping[str, int]
    detail: str = ""

    def safe_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "project_id": self.project_id,
            "counts": dict(self.counts),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class MetricsSnapshot:
    project_id: str
    counts: Mapping[str, int]
    by_state: Mapping[str, Mapping[str, int]]

    def safe_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "counts": dict(self.counts),
            "by_state": {key: dict(value) for key, value in self.by_state.items()},
        }


@dataclass(frozen=True)
class OperatorRow:
    """A safe, immutable row returned to a transport or UI read model."""

    kind: str
    project_id: str
    values: Mapping[str, Any]

    def safe_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "project_id": self.project_id,
            "values": redact(dict(self.values)),
        }


def _json(value: str | None) -> Any:
    if not value:
        return {}
    try:
        return redact(json.loads(value))
    except (TypeError, ValueError):
        return {"unparseable": True}


class OperatorReadModel:
    """Read-only query facade over a SQLite connection."""

    _STATE_TABLES = ("tasks", "runs", "attempts", "jobs", "recovery_records")
    _HEALTH_TABLES = (*_STATE_TABLES, "dead_letters")

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def health(self, project_id: str | None = None) -> HealthSnapshot:
        """Return an aggregate health view without exposing row payloads."""

        counts: dict[str, int] = {}
        try:
            for table in self._HEALTH_TABLES:
                counts[table] = self._count(table, project_id)
            return HealthSnapshot("ok", project_id, counts)
        except sqlite3.Error as error:
            return HealthSnapshot("degraded", project_id, counts, type(error).__name__)

    def metrics(self, project_id: str) -> MetricsSnapshot:
        """Return stable counts suitable for a metrics endpoint."""

        counts: dict[str, int] = {}
        by_state: dict[str, dict[str, int]] = {}
        for table in self._STATE_TABLES:
            rows = self._state_rows(table, project_id)
            state_counts = Counter(str(row["state"]) for row in rows)
            by_state[table] = dict(sorted(state_counts.items()))
            counts[table] = len(rows)
        dead_letter_count = self._count("dead_letters", project_id)
        counts["dead_letters"] = dead_letter_count
        by_state["dead_letters"] = {"dead_letter": dead_letter_count}
        counts["outbox_pending"] = self._count(
            "outbox_events", project_id, "published_at IS NULL"
        )
        counts["outbox_total"] = self._count("outbox_events", project_id)
        return MetricsSnapshot(project_id, counts, by_state)

    def list_runs(self, project_id: str, *, limit: int = 100) -> tuple[OperatorRow, ...]:
        rows = self._select(
            "runs",
            project_id,
            (
                "run_id", "task_id", "workflow_id", "workflow_version",
                "engine_id", "engine_version", "config_revision_id", "state", "version",
            ),
            limit=limit,
        )
        return tuple(self._row("run", project_id, row) for row in rows)

    def list_jobs(self, project_id: str, *, limit: int = 100) -> tuple[OperatorRow, ...]:
        rows = self._select(
            "jobs",
            project_id,
            ("job_id", "kind", "state", "scheduled_at", "lease_id", "fencing_token", "version"),
            limit=limit,
        )
        return tuple(self._row("job", project_id, row) for row in rows)

    def list_outbox(self, project_id: str, *, limit: int = 100) -> tuple[OperatorRow, ...]:
        rows = self._select(
            "outbox_events",
            project_id,
            ("event_id", "event_type", "created_at", "available_at", "published_at", "attempts"),
            limit=limit,
        )
        return tuple(self._row("outbox", project_id, row) for row in rows)

    def list_dead_letters(self, project_id: str, *, limit: int = 100) -> tuple[OperatorRow, ...]:
        rows = self._select(
            "dead_letters",
            project_id,
            ("dead_letter_id", "job_id", "reason", "payload_json", "created_at"),
            limit=limit,
        )
        return tuple(self._row("dead_letter", project_id, row) for row in rows)

    def list_audit(self, project_id: str, *, limit: int = 100) -> tuple[OperatorRow, ...]:
        rows = self._select(
            "audit_records",
            project_id,
            ("audit_id", "action", "actor_id", "occurred_at", "payload_json"),
            limit=limit,
        )
        return tuple(self._row("audit", project_id, row) for row in rows)

    def audit_page(
        self, project_id: str, *, action: str, page: int, size: int
    ) -> dict[str, Any]:
        """Read one stable, project-scoped audit page without fetching private fields."""
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("invalid audit project")
        if not isinstance(action, str) or len(action) > 128:
            raise ValueError("invalid audit action")
        if type(page) is not int or not 0 <= page <= 1000:
            raise ValueError("invalid audit page")
        if type(size) is not int or not 1 <= size <= 100:
            raise ValueError("invalid audit page size")
        rows = self._connection.execute(
            "SELECT audit_id, action, occurred_at FROM audit_records "
            "WHERE project_id = ? AND (? = '' OR action = ?) "
            "ORDER BY occurred_at, audit_id LIMIT ? OFFSET ?",
            (project_id, action, action, size + 1, page * size),
        ).fetchall()
        return {
            "project_id": project_id,
            "items": [redact(dict(row)) for row in rows[:size]],
            "has_next": len(rows) > size,
        }

    def list_recovery(self, project_id: str, *, limit: int = 100) -> tuple[OperatorRow, ...]:
        rows = self._select(
            "recovery_records",
            project_id,
            ("recovery_id", "resource_type", "resource_id", "state", "reason", "payload_json",
             "created_at", "updated_at"),
            limit=limit,
        )
        return tuple(self._row("recovery", project_id, row) for row in rows)

    def _count(self, table: str, project_id: str | None, predicate: str | None = None) -> int:
        allowed = set(self._HEALTH_TABLES) | {"outbox_events"}
        if table not in allowed:
            raise ValueError("unsupported read model table")
        clauses: list[str] = []
        parameters: list[Any] = []
        if project_id is not None:
            clauses.append("project_id = ?")
            parameters.append(project_id)
        if predicate:
            clauses.append(predicate)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        row = self._connection.execute(f"SELECT COUNT(*) AS count FROM {table}{where}", parameters).fetchone()
        return int(row["count"]) if row is not None else 0

    def _state_rows(self, table: str, project_id: str) -> list[sqlite3.Row]:
        return list(self._select(table, project_id, ("state",), limit=10000))

    def _select(
        self,
        table: str,
        project_id: str,
        columns: tuple[str, ...],
        *,
        limit: int,
    ) -> list[sqlite3.Row]:
        allowed = {
            "runs", "jobs", "outbox_events", "dead_letters", "audit_records",
            "recovery_records", "tasks", "attempts",
        }
        if table not in allowed:
            raise ValueError("unsupported read model table")
        if not isinstance(limit, int) or limit < 1 or limit > 10000:
            raise ValueError("limit must be between 1 and 10000")
        order_column = {
            "runs": "run_id",
            "jobs": "scheduled_at",
            "outbox_events": "created_at",
            "dead_letters": "created_at",
            "audit_records": "occurred_at",
            "recovery_records": "updated_at",
            "tasks": "created_at",
            "attempts": "attempt_id",
        }[table]
        sql = (
            f"SELECT {', '.join(columns)} FROM {table} "
            f"WHERE project_id = ? ORDER BY {order_column}, rowid LIMIT ?"
        )
        return list(self._connection.execute(sql, (project_id, limit)).fetchall())

    def _row(self, kind: str, project_id: str, row: sqlite3.Row) -> OperatorRow:
        values: dict[str, Any] = {}
        for key in row.keys():  # noqa: SIM118
            value = row[key]
            if key.endswith("_json"):
                values[key[:-5]] = _json(value)
            else:
                values[key] = value
        return OperatorRow(kind, project_id, redact(values))
