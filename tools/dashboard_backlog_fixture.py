"""Build the dashboard dispatch backlog fixture from read-only, disposable snapshots."""

import json

from mandor_lab.application import ApplicationBoundary
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

PROJECT = "preview-local"
MAX_JOBS = 16


def read_backlog(transport: LocalTransport) -> dict[str, int]:
    """Count selected dispatch states without exporting any job identifiers or metadata."""
    result = transport.handle({
        "kind": "query", "name": "jobs",
        "payload": {"project_id": PROJECT, "limit": MAX_JOBS + 1},
    })
    if not result["ok"]:
        raise ValueError("fixture jobs query unavailable")
    rows = result["data"]["items"]
    if len(rows) > MAX_JOBS:
        raise ValueError("fixture jobs exceed the snapshot bound")
    counts = {"pending": 0, "retry": 0, "unknown": 0}
    for row in rows:
        if row["kind"] != "job" or row["project_id"] != PROJECT:
            raise ValueError("unexpected fixture job scope")
        values = row["values"]
        state = values["state"]
        if values["kind"] == "dispatch" and state in counts:
            counts[state] += 1
    return counts


def snapshot(*, incident: bool) -> dict[str, int]:
    with SQLiteStore.open(":memory:") as store:
        for project in (PROJECT, "other"):
            store.create_project(project, "Synthetic project")
        for job, project, kind, state in (
            ("job_wait", PROJECT, "dispatch", "pending"),
            ("job_done", PROJECT, "dispatch", "dispatched"),
            ("job_non_dispatch", PROJECT, "maintenance", "pending"),
            ("job_outside", "other", "dispatch", "pending"),
        ):
            store.create_job(job, project, kind=kind, state=state)
        if incident:
            store.create_job("job_retry", PROJECT, kind="dispatch", state="retry")
            store.create_job("job_unknown", PROJECT, kind="dispatch", state="unknown")
        with store.transaction() as connection:
            connection.execute("PRAGMA query_only = ON")
        return read_backlog(LocalTransport(ApplicationBoundary(store=store)))


def build_fixture() -> dict:
    return {
        "schema_version": 1, "healthy": snapshot(incident=False), "incident": snapshot(incident=True),
    }


if __name__ == "__main__":
    print(json.dumps(build_fixture(), indent=2))
