"""Tamper-evident fingerprints for the append-only audit table."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class AuditIntegrity:
    """A safe digest and record count that operators can retain as evidence."""

    project_id: str
    record_count: int
    digest: str


def audit_fingerprint(connection: sqlite3.Connection, project_id: str) -> AuditIntegrity:
    """Compute a deterministic hash chain over one project's audit records."""

    rows = connection.execute(
        """
        SELECT audit_id, project_id, action, actor_id, occurred_at, payload_json
        FROM audit_records
        WHERE project_id = ?
        ORDER BY occurred_at, audit_id
        """,
        (project_id,),
    ).fetchall()
    state = hashlib.sha256(b"mandor-audit-v1").digest()
    for row in rows:
        payload = row["payload_json"] if isinstance(row, sqlite3.Row) else row[5]
        canonical = json.dumps(
            {
                "audit_id": row["audit_id"] if isinstance(row, sqlite3.Row) else row[0],
                "project_id": row["project_id"] if isinstance(row, sqlite3.Row) else row[1],
                "action": row["action"] if isinstance(row, sqlite3.Row) else row[2],
                "actor_id": row["actor_id"] if isinstance(row, sqlite3.Row) else row[3],
                "occurred_at": row["occurred_at"] if isinstance(row, sqlite3.Row) else row[4],
                "payload_json": payload,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        state = hashlib.sha256(state + canonical).digest()
    return AuditIntegrity(project_id, len(rows), state.hex())


def verify_audit_fingerprint(
    connection: sqlite3.Connection,
    project_id: str,
    expected_digest: str,
) -> AuditIntegrity:
    """Raise a stable conflict if the retained audit fingerprint no longer matches."""

    actual = audit_fingerprint(connection, project_id)
    if actual.digest != expected_digest:
        from mandor_lab.domain.errors import DomainError, ErrorCode

        raise DomainError(
            ErrorCode.CONFLICT,
            "Audit integrity fingerprint mismatch",
            details={
                "project_id": project_id,
                "expected_digest": expected_digest,
                "actual_digest": actual.digest,
            },
        )
    return actual
