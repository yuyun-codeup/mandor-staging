import json
import subprocess
import sys
from copy import deepcopy

import pytest

from mandor_lab.storage import project_restore as rehearsal
from mandor_lab.storage.project_restore import export_fixture_graph, restore_fixture_graph
from mandor_lab.storage.project_restore_plan import RestorePlanError
from mandor_lab.storage.sqlite import SQLiteStore

PROJECT = "fixture-project-1"
OTHER = "fixture-project-2"


def export(store, project=PROJECT):
    with store.transaction() as con:
        return export_fixture_graph(con, bound_project=project, requested_project=project)


@pytest.fixture
def source():
    with SQLiteStore.open(":memory:") as store:
        for i, p in enumerate((PROJECT, OTHER), 1):
            store.create_project(p, "Omitted project name")
            store.create_task(f"fixture-task-{i}", p, "Omitted title", state="review")
            store.create_run(f"fixture-run-{i}", p, f"fixture-task-{i}", state="running")
            store.create_step(f"fixture-step-{i}", p, f"fixture-run-{i}", state="waiting_gate")
            store.create_job(f"job-{i}", p)
        store.create_task("fixture-task-3", PROJECT, "Unrelated branch of the graph")
        with store.transaction() as con:
            con.execute("UPDATE tasks SET version = 5")
        yield store


def test_roundtrip_new_destination_scoped_graph_deterministic_and_source_unchanged(source):
    with source.transaction() as con:
        before = list(con.iterdump())
        changes = con.total_changes
    expected = export(source)
    assert set(expected) == {"schema", "schema_version", "project_id", "tasks", "runs", "steps"}
    assert "Omitted" not in json.dumps(expected) and OTHER not in json.dumps(expected)
    expected["tasks"].reverse()  # A valid manifest need not arrive in canonical order.
    with restore_fixture_graph(json.loads(json.dumps(expected)), bound_project=PROJECT) as target:
        assert export(target) == export(source)
        with target.transaction() as con:
            assert [tuple(r)[1:] for r in con.execute("PRAGMA database_list")] == [("main", "")]
            assert [r[0] for r in con.execute("SELECT project_id FROM projects")] == [PROJECT]
            assert con.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
            assert {r[0] for r in con.execute("SELECT title FROM tasks")} == {"Synthetic task"}
            assert not list(con.execute("PRAGMA foreign_key_check"))
        target.create_task("fixture-task-9", PROJECT, "Destination only")
    with source.transaction() as con:
        assert list(con.iterdump()) == before and con.total_changes == changes


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda m: m.update(schema_version=2), "unsupported_fixture_schema"),
        (lambda m: m.update(schema_version=True), "unsupported_fixture_schema"),
        (lambda m: m.update(schema="different"), "unsupported_fixture_schema"),
        (lambda m: m.update(project_id=OTHER), "project_scope_denied"),
        (lambda m: m["steps"][0].update(project_id=OTHER), "project_scope_denied"),
        (lambda m: m["runs"][0].update(task_id="fixture-task-2"), "inconsistent_project_graph"),
        (lambda m: m["steps"][0].update(run_id="absent"), "inconsistent_project_graph"),
        (lambda m: m["steps"].append(m["steps"][0]), "invalid_fixture_manifest"),
        (lambda m: m["tasks"][0].update(title="unexpected"), "invalid_fixture_manifest"),
        (lambda m: m["tasks"][0].update(task_id="not-a-fixture"), "invalid_fixture_manifest"),
        (lambda m: m["steps"][0].update(version=True), "invalid_fixture_manifest"),
        (lambda m: m["runs"][0].update(state="invalid"), "invalid_fixture_manifest"),
        (lambda m: m.update(steps=[{}] * 1001), "invalid_fixture_manifest"),
        (lambda m: m.update(jobs=[]), "invalid_fixture_manifest"),
    ],
)
def test_invalid_manifests_are_rejected_before_opening_destination(source, monkeypatch, mutate, reason):
    manifest = deepcopy(export(source))
    mutate(manifest)
    monkeypatch.setattr(SQLiteStore, "open", lambda *_: pytest.fail("Allocated a destination"))
    with (
        pytest.raises(RestorePlanError, match=f"^{reason}$"),
        restore_fixture_graph(manifest, bound_project=PROJECT),
    ):
        pytest.fail("Exposed a partial restore")


def test_post_write_verification_failure_rolls_back_before_disposal(source, monkeypatch):
    manifest = export(source)
    close = SQLiteStore.close
    counts = []

    def inspect_before_close(store):
        with store.transaction() as con:
            counts.extend(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                          for t in ("projects", "tasks", "runs", "steps"))
        close(store)

    with monkeypatch.context() as patch:
        patch.setattr(rehearsal, "export_fixture_graph", lambda *a, **kw: {})
        patch.setattr(SQLiteStore, "close", inspect_before_close)
        with (
            pytest.raises(RestorePlanError, match="^fixture_roundtrip_mismatch$"),
            restore_fixture_graph(manifest, bound_project=PROJECT),
        ):
            pytest.fail("Exposed a partial restore")
    assert counts == [0, 0, 0, 0]
    assert export(source) == manifest


def test_empty_graph_and_file_source_boundary(tmp_path):
    with SQLiteStore.open(":memory:") as source:
        source.create_project(PROJECT, "Synthetic")
        manifest = export(source)
    with restore_fixture_graph(manifest, bound_project=PROJECT) as target:
        assert export(target) == manifest
    with (
        SQLiteStore.open(tmp_path / "fixture.db") as disk,
        pytest.raises(RestorePlanError, match="^disposable_fixture_required$"),
    ):
        export(disk)


def test_cli_fixture_entrypoint_outputs_aggregate_evidence_only():
    run = subprocess.run(
        [sys.executable, "-m", "mandor_lab.storage.project_restore"],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(run.stdout) == {
        "evidence": "synthetic-only", "roundtrip": True, "tasks": 1, "runs": 1, "steps": 1,
    }
