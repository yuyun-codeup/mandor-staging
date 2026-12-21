"""Emit the preview's public audit projection using a disposable synthetic store only."""

import json
from datetime import UTC, datetime

from mandor_lab.application import ApplicationBoundary
from mandor_lab.observability.audit import AuditLog
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport


PREVIEW_PROJECT = "preview-local"
PUBLIC_FIELDS = ("audit_id", "action", "occurred_at")


def read_preview_audit(transport: LocalTransport, project: str) -> dict:
    """Read one fixed synthetic scope. Never serialize the transport envelope."""
    if project != PREVIEW_PROJECT:
        raise ValueError("invalid fixture scope")
    response = transport.handle({
        "kind": "query",
        "name": "audit",
        "payload": {"project_id": project, "limit": 10},
    })
    if not response["ok"]:
        raise RuntimeError("fixture audit query unavailable")
    items = []
    for row in response["data"]["items"]:
        if row["kind"] != "audit" or row["project_id"] != project:
            raise ValueError("unexpected fixture audit row")
        items.append({key: row["values"][key] for key in PUBLIC_FIELDS})
    return {"schema_version": 1, "items": items}


def build_fixture() -> dict:
    store = SQLiteStore.open(":memory:")
    try:
        project = PREVIEW_PROJECT
        other = "preview-other"
        for key in (project, other):
            store.create_project(key, "Synthetic project")
        with store.transaction(immediate=True) as connection:
            log = AuditLog()
            for minute, (scope, record_id, action) in enumerate((
                (project, "audit_001", "run.created"),
                (other, "audit_outside", "other.project.action"),
                (project, "audit_002", "review.requested"),
                (project, "audit_003", "run.created"),
                (project, "audit_004", "run.created"),
            )):
                log.append(
                    connection, audit_id=record_id, project_id=scope, action=action,
                    actor_id="fixture-actor", payload={"note": "not for the dashboard"},
                    occurred_at=datetime(2026, 1, 15, 10, minute, tzinfo=UTC),
                )
        connection.execute("PRAGMA query_only = ON")
        transport = LocalTransport(ApplicationBoundary(store=store))
        return read_preview_audit(transport, project)
    finally:
        store.close()


if __name__ == "__main__":
    print(json.dumps(build_fixture(), indent=2))
