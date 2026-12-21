from dataclasses import asdict
from sqlite3 import connect

import pytest

from mandor_lab.storage.project_restore_plan import (
    ProjectRestoreInventory,
    RestorePlanError,
    plan_fixture_project_restore,
)
from mandor_lab.storage.sqlite import SQLiteStore


@pytest.fixture
def graph():
    with SQLiteStore.open() as store:
        for project in ("alpha", "beta", "empty"):
            store.create_project(project, "Private fixture name")
        for project in ("alpha", "beta"):
            store.create_task(f"{project}-task", project, "Do not expose this title")
            store.create_run(f"{project}-run", project, f"{project}-task")
            store.create_step(f"{project}-step", project, f"{project}-run")
        store.create_task("extra-task", "beta", "Only beta can see this task")
        yield store


def inspect(connection, project):
    return plan_fixture_project_restore(connection, bound_project=project, requested_project=project)


def test_public_entry_returns_only_scoped_counts_without_writes(graph):
    with graph.transaction() as con:
        con.execute("PRAGMA query_only = ON")
        before = con.total_changes
        first = inspect(con, "alpha")
        assert asdict(first) == {"tasks": 1, "runs": 1, "steps": 1}
        assert inspect(con, "beta") == ProjectRestoreInventory(2, 1, 1)
        assert inspect(con, "empty") == ProjectRestoreInventory(0, 0, 0)
        assert inspect(con, "alpha") == first
        assert con.in_transaction and con.total_changes == before


@pytest.mark.parametrize(
    ("bound", "requested"),
    [("alpha", "beta"), ("absent", "absent"), ("", ""), (" alpha ", " alpha "), (None, None)],
)
def test_unknown_or_mismatched_scope_has_no_diagnostic_payload(graph, bound, requested):
    with graph.transaction() as con, pytest.raises(RestorePlanError, match="^project_scope_denied$"):
        plan_fixture_project_restore(con, bound_project=bound, requested_project=requested)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE runs SET task_id = 'beta-task' WHERE run_id = 'alpha-run'",
        "UPDATE steps SET run_id = 'missing' WHERE step_id = 'alpha-step'",
    ],
)
def test_inconsistent_selected_graph_is_rejected_not_silently_undercounted(graph, statement):
    with graph.transaction() as con:
        # Make a broken fixture transaction without committing invalid data.
        con.execute("PRAGMA defer_foreign_keys = ON")
        con.execute(statement)
        with pytest.raises(RestorePlanError, match="^inconsistent_project_graph$"):
            inspect(con, "alpha")
        assert inspect(con, "beta") == ProjectRestoreInventory(2, 1, 1)
        con.rollback()


def test_file_backed_database_is_rejected_before_reading_tables(tmp_path):
    connection = connect(tmp_path / "disposable.db")
    try:
        with pytest.raises(RestorePlanError, match="^disposable_fixture_required$"):
            inspect(connection, "alpha")
    finally:
        connection.close()


def test_attached_schema_is_rejected(graph):
    with graph.transaction() as con:
        con.execute("ATTACH DATABASE ':memory:' AS other")
        with pytest.raises(RestorePlanError, match="^disposable_fixture_required$"):
            inspect(con, "alpha")


def test_missing_schema_returns_stable_reason_without_sql_details():
    connection = connect(":memory:")
    try:
        with pytest.raises(RestorePlanError, match="^fixture_unavailable$"):
            inspect(connection, "alpha")
    finally:
        connection.close()
