import json
import socket
import sqlite3
import subprocess
import sys
import tempfile

import pytest

from mandor_lab import operator_preflight as preflight
from mandor_lab.config_sqlite import SQLiteConfigRegistry
from mandor_lab.observability import AuditLog
from mandor_lab.storage.sqlite import MIGRATIONS, SQLiteStore


def _cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "mandor_lab.operator_preflight", *args],
        capture_output=True, text=True, check=False,
    )


def _hold(report):
    assert report["decision"] == "HOLD"
    assert report["evidence"] == "disposable-local-observation" and report["provider_mode"] == "disabled"
    assert all(report[field] is False for field in ("pilot_authorized", "release_authorized", "publish_authorized"))
    assert report["checks"]["emergency_brake"] == {
        "state": "unknown", "reason_code": "no_authoritative_local_brake_source",
    }


def _snapshot(path):
    return {item.name: (item.read_bytes(), item.stat().st_mtime_ns) for item in path.iterdir()}


def test_cli_observes_schema_and_active_project_but_always_holds():
    run = _cli()
    assert run.returncode == 0 and run.stderr == ""
    report = json.loads(run.stdout)
    _hold(report)
    checks = report["checks"]
    assert checks["schema"] == {
        "state": "observed", "reason_code": "schema_matches_checkout",
        "sqlite_version": sqlite3.sqlite_version, "migration_version": MIGRATIONS[-1][0],
    }
    assert checks["integrity"]["reason_code"] == "physical_and_scoped_checks_match"
    assert checks["active_config"] == {
        "state": "observed", "reason_code": "active_revision_read", "revision_version": 7,
    }
    assert not any(identifier in run.stdout for identifier in (
        "fixture-observed-project", "fixture-neighbor-project", "fixture-config", ".sqlite",
    ))


@pytest.mark.parametrize(
    ("case", "check", "state", "reason"),
    [
        ("missing-target", "target", "missing", "disposable_target_missing"),
        ("missing-project", "project_scope", "missing", "bound_project_missing"),
        ("missing-config", "active_config", "missing", "active_config_missing"),
        ("malformed-target", "target", "unknown", "disposable_target_unreadable"),
        ("malformed-config", "active_config", "unknown", "stored_config_invalid"),
        ("unsupported-schema", "schema", "unknown", "schema_version_mismatch"),
        ("broken-graph", "integrity", "unknown", "scoped_relationship_mismatch"),
        ("foreign-scope", "project_scope", "unknown", "foreign_scope_denied"),
    ],
)
def test_cli_rejects_missing_invalid_or_foreign_evidence_without_claiming_readiness(case, check, state, reason):
    run = _cli("--case", case)
    assert run.returncode == 1 and run.stderr == ""
    report = json.loads(run.stdout)
    _hold(report)
    assert report["checks"][check]["state"] == state
    assert report["checks"][check]["reason_code"] == reason
    assert report["checks"]["active_config"]["state"] != "observed"
    assert "incomplete_fixture_config" not in run.stdout


def test_readonly_check_leaves_bytes_and_contained_files_unchanged(tmp_path, monkeypatch):
    target = preflight._DisposableTarget(tmp_path)
    preflight._provision(target, "healthy")
    before = _snapshot(tmp_path)
    actual = sqlite3.connect
    statements = []

    def connect(path, **kwargs):
        assert "?mode=ro&immutable=1" in path and kwargs["uri"] is True
        connection = actual(path, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    def reject_migration(*args, **kwargs):
        pytest.fail("An observation tried to open a writable or migrating store")

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(SQLiteStore, "open", reject_migration)
    report = preflight._observe(target, requested_project=target.bound_project)
    _hold(report)
    assert report["checks"]["active_config"]["revision_version"] == 7
    assert _snapshot(tmp_path) == before
    assert statements and all(
        line.strip().split()[0] in {"PRAGMA", "SELECT", "BEGIN", "COMMIT"}
        for line in statements
    )


def test_foreign_scope_rejected_before_sqlite_access(tmp_path, monkeypatch):
    target = preflight._DisposableTarget(tmp_path)
    preflight._provision(target, "healthy")

    def reject(*args, **kwargs):
        pytest.fail("Foreign scope should not open a connection")

    monkeypatch.setattr(sqlite3, "connect", reject)
    report = preflight._observe(target, requested_project=preflight._OTHER)
    assert report["checks"]["project_scope"]["reason_code"] == "foreign_scope_denied"
    _hold(report)


def test_arbitrary_database_path_is_rejected_before_touching_it(tmp_path):
    path = tmp_path / "sentinel.sqlite"
    path.write_bytes(b"ordinary file outside fixture")
    run = _cli("--database", str(path))
    assert run.returncode == 2 and not run.stdout
    assert str(path) not in run.stderr
    assert path.read_bytes() == b"ordinary file outside fixture"


@pytest.mark.parametrize("sidecar", ["-wal", "-shm", "-journal"])
def test_open_or_dirty_snapshot_not_used(tmp_path, monkeypatch, sidecar):
    target = preflight._DisposableTarget(tmp_path)
    preflight._provision(target, "healthy")
    target.database.with_name(target.database.name + sidecar).write_bytes(b"fixture pending state")

    def reject(*args, **kwargs):
        pytest.fail("Pending state must not be ignored by immutable open")

    monkeypatch.setattr(sqlite3, "connect", reject)
    report = preflight._observe(target, requested_project=target.bound_project)
    assert report["checks"]["target"]["reason_code"] == "disposable_target_not_quiescent"
    _hold(report)


def test_nonregular_target_cannot_escape_owned_directory(tmp_path):
    other = tmp_path / "other"
    other.write_bytes(b"sentinel")
    directory = tmp_path / "fixture"
    directory.mkdir()
    target = preflight._DisposableTarget(directory)
    target.database.symlink_to(other)
    report = preflight._observe(target, requested_project=target.bound_project)
    assert report["checks"]["target"]["reason_code"] == "disposable_target_not_regular"
    assert other.read_bytes() == b"sentinel"
    _hold(report)


def test_fixture_signals_are_not_authoritative_brake_state(tmp_path):
    target = preflight._DisposableTarget(tmp_path)
    preflight._provision(target, "healthy")
    with SQLiteStore.open(target.database) as store:
        registry = SQLiteConfigRegistry(store, bound_project_id=target.bound_project)
        registry.create_revision(
            project_id=target.bound_project, revision_id="fixture-signal", version=8,
            payload={"emergency_brake": False},
        )
        registry.activate(target.bound_project, "fixture-signal")
        with store.transaction() as con:
            AuditLog().append(
                con, audit_id="fixture-ui-only-signal", project_id=target.bound_project,
                actor_id="fixture", action="publish.emergency_brake.observed", payload={"status": "disengaged"},
            )
            con.execute(
                "UPDATE project_config_revisions SET payload_json = ? WHERE project_id = ?",
                ('{"incomplete":', preflight._OTHER),
            )
    report = preflight._observe(target, requested_project=target.bound_project)
    _hold(report)
    assert report["checks"]["active_config"]["revision_version"] == 8


def test_fixture_runs_without_network_and_always_removes_owned_target(tmp_path, monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Preflight tried to open a socket")

    monkeypatch.setattr(socket, "socket", reject)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    _hold(preflight.run_preflight())
    _hold(preflight.run_preflight("malformed-config"))
    assert list(tmp_path.iterdir()) == []
