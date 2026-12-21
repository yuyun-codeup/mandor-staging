"""Restore a synthetic, project-scoped graph into a new disposable SQLite database."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from mandor_lab.domain.states import RunState, StepState, TaskState
from mandor_lab.storage.project_restore_plan import RestorePlanError, plan_fixture_project_restore
from mandor_lab.storage.sqlite import SQLiteStore

_SCHEMA = "mandor.fixture-project-graph"
_MAX_ROWS = 1000  # Per table. Reject instead of truncating the graph.
_TABLES = {
    "tasks": (("project_id", "task_id", "state", "version"), TaskState),
    "runs": (("project_id", "run_id", "task_id", "state", "version"), RunState),
    "steps": (("project_id", "step_id", "run_id", "state", "version"), StepState),
}
_ID = {name: re.compile(rf"fixture-{name}-[0-9]{{1,9}}") for name in ("project", "task", "run", "step")}
_STAMP = "2000-01-01T00:00:00+00:00"


def _valid_id(value, kind):
    return type(value) is str and _ID[kind].fullmatch(value) is not None


def _require_scope(bound, requested):
    if not _valid_id(bound, "project") or type(requested) is not str or requested != bound:
        raise RestorePlanError("project_scope_denied")


def _validated(manifest, bound):
    if type(manifest) is not dict or set(manifest) != {
        "schema", "schema_version", "project_id", *_TABLES
    }:
        raise RestorePlanError("invalid_fixture_manifest")
    if (
        manifest["schema"] != _SCHEMA
        or type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != 1
    ):
        raise RestorePlanError("unsupported_fixture_schema")
    _require_scope(bound, manifest["project_id"])
    parsed = {"schema": _SCHEMA, "schema_version": 1, "project_id": bound}
    parents = None
    for table, (columns, state_enum) in _TABLES.items():
        rows = manifest[table]
        if type(rows) is not list or len(rows) > _MAX_ROWS:
            raise RestorePlanError("invalid_fixture_manifest")
        ids, checked = set(), []
        key = columns[1]
        for row in rows:
            if type(row) is not dict or set(row) != set(columns):
                raise RestorePlanError("invalid_fixture_manifest")
            _require_scope(bound, row["project_id"])
            if not _valid_id(row[key], key.removesuffix("_id")) or row[key] in ids:
                raise RestorePlanError("invalid_fixture_manifest")
            if parents is not None:
                parent_id = row[columns[2]]
                if type(parent_id) is not str or parent_id not in parents:
                    raise RestorePlanError("inconsistent_project_graph")
            if (
                type(row["state"]) is not str
                or row["state"] not in {state.value for state in state_enum}
                or type(row["version"]) is not int
                or not 1 <= row["version"] <= 2**63 - 1
            ):
                raise RestorePlanError("invalid_fixture_manifest")
            ids.add(row[key])
            checked.append({column: row[column] for column in columns})
        parsed[table] = sorted(checked, key=lambda row: row[key])
        parents = ids
    return parsed


def export_fixture_graph(
    connection: sqlite3.Connection, *, bound_project: str, requested_project: str
) -> dict:
    """Export the supported graph from one snapshot of a trusted synthetic fixture."""
    _require_scope(bound_project, requested_project)
    if not connection.in_transaction:
        raise RestorePlanError("fixture_snapshot_required")
    inventory = plan_fixture_project_restore(
        connection, bound_project=bound_project, requested_project=requested_project
    )
    if max(inventory.tasks, inventory.runs, inventory.steps) > _MAX_ROWS:
        raise RestorePlanError("invalid_fixture_manifest")
    return _select_fixture_graph(connection, bound_project)


def _select_fixture_graph(connection: sqlite3.Connection, bound_project: str) -> dict:
    """Read a bound graph after the caller establishes which fixture database it owns."""
    result = {"schema": _SCHEMA, "schema_version": 1, "project_id": bound_project}
    for table, (columns, _) in _TABLES.items():
        # All table and column names are module constants; the only input is bound.
        sql = f"SELECT {', '.join(columns)} FROM main.{table} WHERE project_id = ?"
        result[table] = [dict(zip(columns, row, strict=True)) for row in connection.execute(
            sql, (bound_project,)
        )]
    return _validated(result, bound_project)


def _insert_fixture_graph(con: sqlite3.Connection, graph: dict, bound_project: str) -> None:
    """Write a validated graph as part of a caller-owned fixture transaction."""
    con.execute(
        "INSERT INTO projects(project_id, name, created_at) VALUES (?, ?, ?)",
        (bound_project, "Synthetic project", _STAMP),
    )
    for row in graph["tasks"]:
        con.execute(
            "INSERT INTO tasks(project_id, task_id, state, version, title, created_at)"
            " VALUES (:project_id, :task_id, :state, :version, 'Synthetic task', :stamp)",
            {**row, "stamp": _STAMP},
        )
    for row in graph["runs"]:
        con.execute(
            "INSERT INTO runs(project_id, run_id, task_id, state, version,"
            " workflow_id, workflow_version, engine_id, engine_version,"
            " config_revision_id, created_at) VALUES (:project_id, :run_id, :task_id,"
            " :state, :version, 'fixture', '1', 'fixture', '1', 'fixture', :stamp)",
            {**row, "stamp": _STAMP},
        )
    for row in graph["steps"]:
        con.execute(
            "INSERT INTO steps(project_id, step_id, run_id, state, version, kind, role)"
            " VALUES (:project_id, :step_id, :run_id, :state, :version, 'fixture', 'fixture')",
            row,
        )


@contextmanager
def restore_fixture_graph(manifest: dict, *, bound_project: str) -> Iterator[SQLiteStore]:
    """Yield a newly allocated in-memory store only after an atomic, verified restore."""
    graph = _validated(manifest, bound_project)
    with SQLiteStore.open(":memory:") as destination:
        with destination.transaction() as con:
            _insert_fixture_graph(con, graph, bound_project)
            observed = export_fixture_graph(
                con, bound_project=bound_project, requested_project=bound_project
            )
            if observed != graph:
                raise RestorePlanError("fixture_roundtrip_mismatch")
        yield destination


@contextmanager
def fixture_graph_source() -> Iterator[tuple[SQLiteStore, str]]:
    """Create a disposable in-memory source with one synthetic task/run/step."""
    project = "fixture-project-1"
    with SQLiteStore.open(":memory:") as source:
        source.create_project(project, "Synthetic source")
        source.create_task("fixture-task-1", project, "Synthetic task")
        source.create_run("fixture-run-1", project, "fixture-task-1")
        source.create_step("fixture-step-1", project, "fixture-run-1")
        yield source, project


def main() -> None:
    """Run an isolated demo; take no database paths, manifest files, or credentials."""
    with fixture_graph_source() as (source, project):
        scope = {"bound_project": project, "requested_project": project}
        with source.transaction() as con:
            manifest = export_fixture_graph(con, **scope)
        with (
            restore_fixture_graph(manifest, bound_project=project) as restored,
            restored.transaction() as con,
        ):
            observed = export_fixture_graph(con, **scope)
            if observed != manifest:
                raise RestorePlanError("fixture_roundtrip_mismatch")
            counts = {table: len(observed[table]) for table in _TABLES}
        print(json.dumps({"evidence": "synthetic-only", "roundtrip": True, **counts}))


if __name__ == "__main__":
    main()
