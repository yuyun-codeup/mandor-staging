"""Export only the scoped, read-only run fields needed by the component preview."""

import json

from mandor_lab.application import ApplicationBoundary
from mandor_lab.domain.states import RunState
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

PROJECT = "preview-local"
MAX_RUNS = 16


def read_runs(transport: LocalTransport) -> list[dict[str, str]]:
    response = transport.handle({
        "kind": "query", "name": "runs",
        "payload": {"project_id": PROJECT, "limit": MAX_RUNS + 1},
    })
    if not response["ok"]:
        raise ValueError("fixture runs query unavailable")
    rows = response["data"]["items"]
    if len(rows) > MAX_RUNS:
        raise ValueError("fixture runs exceed the snapshot bound")
    projected = []
    for row in rows:
        if row["kind"] != "run" or row["project_id"] != PROJECT:
            raise ValueError("unexpected fixture run scope")
        values = row["values"]
        projected.append({
            "run_id": values["run_id"],
            "workflow_id": values["workflow_id"],
            "state": RunState(values["state"]).value,
        })
    # IDs define display order, not a start time that the query does not expose.
    return sorted(projected, key=lambda item: item["run_id"], reverse=True)


def snapshot(*, incident: bool) -> list[dict[str, str]]:
    with SQLiteStore.open(":memory:") as store:
        for scope in (PROJECT, "other"):
            store.create_project(scope, "Synthetic project")
            store.create_task(f"task_{scope}", scope, "Fixture task")
        for run_id, scope, workflow, state in (
            ("run_024", PROJECT, "feature-build", RunState.SUCCEEDED),
            ("run_outside", "other", "other-workflow", RunState.CANCELLED),
            ("run_023", PROJECT, "quality-check", RunState.RUNNING),
        ):
            store.create_run(run_id, scope, f"task_{scope}", workflow_id=workflow, state=state)
        if incident:
            store.create_run(
                "run_022", PROJECT, f"task_{PROJECT}",
                workflow_id="incident-rehearsal", state=RunState.RUNNING,
            )
        with store.transaction() as connection:
            connection.execute("PRAGMA query_only = ON")
        return read_runs(LocalTransport(ApplicationBoundary(store=store)))


def build_fixture() -> dict:
    return {
        "schema_version": 1,
        "healthy": snapshot(incident=False),
        "incident": snapshot(incident=True),
    }


if __name__ == "__main__":
    print(json.dumps(build_fixture(), indent=2))
