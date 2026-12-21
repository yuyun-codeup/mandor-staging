"""Read-only inventory of a project's task/run/step graph in a disposable SQLite fixture.

This is a rehearsal preflight, not a backup format, restore operation, or release gate.
It accepts a trusted fixture connection and a scope already bound by its caller; it does
not grant permissions, open files, enumerate projects, or return individual record values.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


class RestorePlanError(ValueError):
    """Stable, detail-free reason for refusing a fixture plan."""


@dataclass(frozen=True, slots=True)
class ProjectRestoreInventory:
    """Aggregate-only preflight for the explicitly supported graph."""

    tasks: int
    runs: int
    steps: int


# Use one snapshot for existence, counts, and relationship checks. Both keys in
# the joins matter: a parent ID belonging to a different project is not evidence.
_INVENTORY = """
SELECT
    EXISTS (SELECT 1 FROM main.projects WHERE project_id = :project),
    (SELECT count(*) FROM main.tasks WHERE project_id = :project),
    (SELECT count(*) FROM main.runs WHERE project_id = :project),
    (SELECT count(*) FROM main.steps WHERE project_id = :project),
    EXISTS (
        SELECT 1 FROM main.runs AS r
        WHERE r.project_id = :project AND NOT EXISTS (
            SELECT 1 FROM main.tasks AS t
            WHERE t.project_id = r.project_id AND t.task_id = r.task_id
        )
    ),
    EXISTS (
        SELECT 1 FROM main.steps AS s
        WHERE s.project_id = :project AND NOT EXISTS (
            SELECT 1 FROM main.runs AS r
            WHERE r.project_id = s.project_id AND r.run_id = s.run_id
        )
    )
"""


def plan_fixture_project_restore(
    connection: sqlite3.Connection, *, bound_project: str, requested_project: str
) -> ProjectRestoreInventory:
    """Inspect a single project's relationships without modifying the caller's transaction."""
    if (
        type(bound_project) is not str
        or not bound_project.strip()
        or bound_project.strip() != bound_project
        or type(requested_project) is not str
        or requested_project != bound_project
    ):
        raise RestorePlanError("project_scope_denied")
    try:
        # No attached schemas, even if they are in memory. A file-backed main
        # database must never be used as evidence for a disposable rehearsal.
        schemas = [(row[1], row[2]) for row in connection.execute("PRAGMA database_list")]
        if ("main", "") not in schemas or any(
            schema not in {("main", ""), ("temp", "")} for schema in schemas
        ):
            raise RestorePlanError("disposable_fixture_required")
        exists, tasks, runs, steps, bad_run, bad_step = connection.execute(
            _INVENTORY, {"project": requested_project}
        ).fetchone()
    except sqlite3.Error:
        raise RestorePlanError("fixture_unavailable") from None
    if not exists:
        raise RestorePlanError("project_scope_denied")
    if bad_run or bad_step:
        raise RestorePlanError("inconsistent_project_graph")
    return ProjectRestoreInventory(tasks, runs, steps)
