"""Emit the preview's public audit projection using a disposable synthetic store only."""

import argparse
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


def read_page_catalog(transport: LocalTransport) -> dict:
    """Record the finite fixture queries; the browser selects pages, never recomputes them."""
    public = read_preview_audit(transport, PREVIEW_PROJECT)["items"]
    if len(public) >= 10:
        raise ValueError("audit fixture exceeds the catalog bound")
    actions = sorted({row["action"] for row in public})
    groups = []
    for action in ["", *actions]:
        pages = []
        for page in range(6):
            response = transport.handle({
                "kind": "query", "name": "audit_page",
                "payload": {"project_id": PREVIEW_PROJECT, "action": action, "page": page, "size": 2},
            })
            if not response["ok"] or response["data"]["project_id"] != PREVIEW_PROJECT:
                raise ValueError("audit fixture page unavailable")
            data = response["data"]
            pages.append(data["items"])
            if not data["has_next"]:
                break
        else:
            raise ValueError("audit fixture page limit exceeded")
        groups.append({"action": action, "pages": pages})
    return {"schema_version": 1, "groups": groups}


def build_fixture(*, paged: bool = False) -> dict:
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
        return read_page_catalog(transport) if paged else read_preview_audit(transport, project)
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", action="store_true", help="export the bounded audit pages")
    print(json.dumps(build_fixture(paged=parser.parse_args().pages), indent=2))
