"""Emit the preview's public audit projection using a disposable synthetic store only."""

import json
from datetime import UTC, datetime

from mandor_lab.observability.audit import AuditLog
from mandor_lab.observability.read_model import OperatorReadModel
from mandor_lab.storage.sqlite import SQLiteStore


def build_fixture() -> dict:
    store = SQLiteStore.open(":memory:")
    try:
        project = "preview-local"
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
            rows = OperatorReadModel(connection).list_audit(project, limit=10)
            fields = ("audit_id", "action", "occurred_at")
            items = []
            for row in rows:
                values = row.safe_dict()["values"]
                items.append({name: values[name] for name in fields})
            return {"schema_version": 1, "items": items}
    finally:
        store.close()


if __name__ == "__main__":
    print(json.dumps(build_fixture(), indent=2))
