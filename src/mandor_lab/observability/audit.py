"""Append-only audit records that participate in the caller's transaction."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mandor_lab.observability.redaction import redact


def _timestamp(value: datetime | None = None) -> str:
    current = value or datetime.now(UTC)
    return current.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class AuditEntry:
    """An immutable audit record."""

    audit_id: str
    project_id: str
    action: str
    actor_id: str
    occurred_at: str
    payload: Mapping[str, Any]


class AuditLog:
    """Write-only audit API; callers supply an already-open SQLite connection."""

    def append(
        self,
        connection: Any,
        *,
        audit_id: str,
        project_id: str,
        action: str,
        actor_id: str,
        payload: Mapping[str, Any] | None = None,
        occurred_at: datetime | None = None,
    ) -> AuditEntry:
        entry = AuditEntry(
            audit_id,
            project_id,
            action,
            actor_id,
            _timestamp(occurred_at),
            redact(dict(payload or {})),
        )
        connection.execute(
            """
            INSERT INTO audit_records(
                audit_id, project_id, action, actor_id, occurred_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                entry.audit_id,
                entry.project_id,
                entry.action,
                entry.actor_id,
                entry.occurred_at,
                json.dumps(entry.payload, sort_keys=True, separators=(",", ":")),
            ),
        )
        return entry

    def list_for_project(self, connection: Any, project_id: str) -> tuple[AuditEntry, ...]:
        rows = connection.execute(
            """
            SELECT audit_id, project_id, action, actor_id, occurred_at, payload_json
            FROM audit_records
            WHERE project_id = ?
            ORDER BY occurred_at, audit_id
            """,
            (project_id,),
        ).fetchall()
        return tuple(
            AuditEntry(
                row["audit_id"],
                row["project_id"],
                row["action"],
                row["actor_id"],
                row["occurred_at"],
                json.loads(row["payload_json"]),
            )
            for row in rows
        )
