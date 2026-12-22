"""Use actual SQLite connections and the local boundary to verify durable config."""

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from mandor_lab import config_rehearsal as fixture
from mandor_lab.application import ApplicationBoundary
from mandor_lab.config import ConfigRegistry, ConfigValidationError
from mandor_lab.config_sqlite import SQLiteConfigRegistry
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability import AuditLog
from mandor_lab.storage import sqlite as sqlite_storage
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

PROJECT = "fixture-alpha"
OTHER = "fixture-beta"


def _create(registry, revision, version, project=PROJECT, payload=None):
    return registry.create_revision(
        project_id=project, revision_id=revision, version=version,
        payload={"feature": [version]} if payload is None else payload,
    )


def _call(transport, name, *, kind="command", project=PROJECT, **payload):
    return transport.handle({
        "kind": kind, "name": name, "correlation_id": "fixture-config",
        "payload": {"project_id": project, **payload},
    })


def _audit(store, project=PROJECT):
    with store.transaction() as con:
        return AuditLog().list_for_project(con, project)


def test_additive_migration_and_local_application_reopen(tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(sqlite_storage, "MIGRATIONS", tuple(
            item for item in sqlite_storage.MIGRATIONS if item[0] < 4
        ))
        with SQLiteStore.open(path) as old:
            old.create_project(PROJECT, "Fixture project")
            old.create_task("fixture-task", PROJECT, "Fixture task")
            old.create_run("legacy-run", PROJECT, "fixture-task")
    with SQLiteStore.open(path) as store:
        assert store.fetch_one("runs", "legacy-run")["config_revision_id"] == "default"
        transport = LocalTransport(ApplicationBoundary(store=store))
        for version in (1, 2):
            assert _call(
                transport, "create_config_revision", revision_id=f"rev-{version}",
                version=version, config={"flag": f"mode-{version}"},
            )["ok"]
        assert _call(transport, "activate_config", revision_id="rev-1")["ok"]
        assert _call(transport, "create_run", task_id="fixture-task", run_id="first-run")["ok"]
    with SQLiteStore.open(path) as store:
        transport = LocalTransport(ApplicationBoundary(store=store))
        items = _call(transport, "config_revisions", kind="query")["data"]["items"]
        assert [row["state"] for row in items] == ["active", "draft"]
        assert _call(transport, "activate_config", revision_id="rev-2")["ok"]
        stale = _call(
            transport, "create_run", task_id="fixture-task", run_id="stale-run",
            config_revision_id="rev-1",
        )
        assert stale["error"]["code"] == "config_conflict"
        assert store.fetch_one("runs", "stale-run") is None
        assert _call(
            transport, "create_run", task_id="fixture-task", run_id="second-run",
            config_revision_id="rev-2",
        )["ok"]
        assert _call(transport, "rollback_config", revision_id="rev-1")["ok"]
        assert _call(transport, "rollback_config", revision_id="rev-1")["ok"]
    with SQLiteStore.open(path) as store:
        registry = SQLiteConfigRegistry(store)
        assert registry.active(PROJECT).revision_id == "rev-1"
        assert registry.get(PROJECT, "rev-2").state == "retired"
        assert store.fetch_one("runs", "first-run")["config_revision_id"] == "rev-1"
        assert store.fetch_one("runs", "second-run")["config_revision_id"] == "rev-2"
        assert [row.action for row in _audit(store)].count("config_revision.rollback") == 1
        assert all(
            set(row.payload) <= {"revision_id", "version", "generation"} for row in _audit(store)
        )
        assert "mode-1" not in str(_audit(store)) and "mode-2" not in str(_audit(store))
        with store.transaction() as con:
            assert con.execute(
                "SELECT COUNT(*) FROM schema_migrations WHERE version = 4",
            ).fetchone()[0] == 1


def test_bound_cross_project_denial_and_database_constraint():
    with SQLiteStore.open() as store:
        for project in (PROJECT, OTHER):
            store.create_project(project, "Synthetic project")
        registry = SQLiteConfigRegistry(store, bound_project_id=PROJECT)
        other = SQLiteConfigRegistry(store, bound_project_id=OTHER)
        _create(other, "other-rev", 1, OTHER)
        _create(other, "shared-rev", 2, OTHER)
        _create(registry, "shared-rev", 1)
        other.activate(OTHER, "other-rev")
        assert other.active(OTHER).revision_id == "other-rev"
        assert registry.active(PROJECT) is None
        assert registry.get(PROJECT, "other-rev") is None
        for invoke in (
            lambda: registry.get(OTHER, "other-rev"),
            lambda: registry.active(OTHER),
            lambda: registry.list_revisions(OTHER),
            lambda: registry.activate(OTHER, "other-rev"),
            lambda: registry.rollback(OTHER, "other-rev"),
            lambda: _create(registry, "forbidden-rev", 3, OTHER),
        ):
            with pytest.raises(DomainError) as error:
                invoke()
            assert error.value.code is ErrorCode.FORBIDDEN
        with pytest.raises(ConfigValidationError):
            registry.activate(PROJECT, "other-rev")
        transport = LocalTransport(ApplicationBoundary(store=store, config_registry=registry))
        denied = _call(transport, "config_revisions", kind="query", project=OTHER)
        assert denied["error"]["code"] == "forbidden"
        with pytest.raises(sqlite3.IntegrityError), store.transaction() as con:
            con.execute(
                """INSERT INTO project_config_active (project_id, revision_id, generation)
                   VALUES (?, ?, 1)""",
                (PROJECT, "other-rev"),
            )
        assert other.active(OTHER).revision_id == "other-rev"
        assert registry.active(PROJECT) is None


def test_durable_revision_does_not_alias_input_or_returned_nested_payload():
    original = {"nested": [{"mode": "fixture"}]}
    with SQLiteStore.open() as store:
        store.create_project(PROJECT, "Fixture")
        registry = SQLiteConfigRegistry(store)
        revision = _create(registry, "rev-1", 1, payload=original)
        original["nested"][0]["mode"] = "changed"
        revision.payload["nested"][0]["mode"] = "also-changed"
        assert revision.payload["nested"][0]["mode"] == "fixture"
        found = registry.get(PROJECT, "rev-1")
        found.safe_dict()["payload"]["nested"][0]["mode"] = "not-saved"
        assert registry.get(PROJECT, "rev-1").payload == {"nested": [{"mode": "fixture"}]}
        assert registry.activate(PROJECT, "rev-1").payload["nested"][0]["mode"] == "fixture"


@pytest.mark.parametrize(
    "version,payload",
    [
        (True, {}), (1.5, {}), ("1", {}), (2**63, {}),
        (1, {"size": "x" * 65_537}), (1, {"value": float("nan")}),
        (1, {"api_token": "fixture-value-do-not-print"}),
        (1, {"nested": ["Bearer fixture-value-do-not-print"]}),
    ],
)
def test_bad_or_sensitive_config_does_not_persist(version, payload):
    with SQLiteStore.open() as store:
        store.create_project(PROJECT, "Fixture")
        app = ApplicationBoundary(store=store)
        response = _call(
            LocalTransport(app), "create_config_revision",
            revision_id="rev-bad", version=version, config=payload,
        )
        assert response["error"]["code"] == "invalid_request"
        assert "fixture-value-do-not-print" not in repr(response)
        assert not app.config_registry.list_revisions(PROJECT)
        assert not _audit(store)


@pytest.mark.parametrize("same_target", [True, False])
def test_competing_pointer_moves_are_idempotent_or_stale_conflict(tmp_path, same_target):
    path = tmp_path / "competition.sqlite"
    with SQLiteStore.open(path) as store:
        store.create_project(PROJECT, "Fixture")
        seed = SQLiteConfigRegistry(store)
        for n in range(1, 4):
            _create(seed, f"rev-{n}", n)
        seed.activate(PROJECT, "rev-1")
    barrier = Barrier(2)

    def move(target):
        with SQLiteStore.open(path) as store:
            registry = SQLiteConfigRegistry(store)
            observe = registry._observe_pointer

            def simultaneously(project_id):
                snapshot = observe(project_id)
                barrier.wait(timeout=6)
                return snapshot

            registry._observe_pointer = simultaneously
            try:
                return registry.activate(PROJECT, target).revision_id
            except DomainError as error:
                return error.code.value

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(move, ("rev-2", "rev-2" if same_target else "rev-3")))
    with SQLiteStore.open(path) as store:
        registry = SQLiteConfigRegistry(store)
        winner = registry.active(PROJECT).revision_id
        if same_target:
            assert answers == ["rev-2", "rev-2"]
        else:
            assert sorted(answers) == ["config_conflict", winner]
        assert sum(revision.state == "active" for revision in registry.list_revisions(PROJECT)) == 1
        assert [item.action for item in _audit(store)].count("config_revision.activate") == 2


def test_aba_and_rollback_audit_failure_are_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / "aba.sqlite"
    with SQLiteStore.open(path) as store, SQLiteStore.open(path) as other:
        store.create_project(PROJECT, "Fixture")
        registry = SQLiteConfigRegistry(store)
        concurrent = SQLiteConfigRegistry(other)
        for n in range(1, 4):
            _create(registry, f"rev-{n}", n)
        registry.activate(PROJECT, "rev-1")
        original = registry._observe_pointer

        def saw_then_aba(project_id):
            observed = original(project_id)
            concurrent.activate(PROJECT, "rev-2")
            concurrent.rollback(PROJECT, "rev-1")
            return observed

        with monkeypatch.context() as patch:
            patch.setattr(registry, "_observe_pointer", saw_then_aba)
            with pytest.raises(DomainError) as error:
                registry.activate(PROJECT, "rev-3")
            assert error.value.code is ErrorCode.CONFIG_CONFLICT
        assert registry.active(PROJECT).revision_id == "rev-1"

        def failed(*args, **kwargs):
            raise RuntimeError("fixture audit failure")

        previous = _audit(store)
        with monkeypatch.context() as patch:
            patch.setattr(AuditLog, "append", failed)
            with pytest.raises(RuntimeError, match="fixture audit failure"):
                registry.rollback(PROJECT, "rev-2")
        assert registry.active(PROJECT).revision_id == "rev-1"
        assert registry.get(PROJECT, "rev-2").state == "retired"
        assert _audit(store) == previous


def test_duplicate_version_across_connections_does_not_replace_configuration(tmp_path):
    path = tmp_path / "duplicate.sqlite"
    with SQLiteStore.open(path) as store:
        store.create_project(PROJECT, "Fixture")
    barrier = Barrier(2)

    def compete(revision_id):
        with SQLiteStore.open(path) as store:
            barrier.wait(timeout=6)
            try:
                return _create(SQLiteConfigRegistry(store), revision_id, 1).revision_id
            except ConfigValidationError:
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, ("rev-a", "rev-b")))
    assert results.count(None) == 1
    winner = next(item for item in results if item is not None)
    with SQLiteStore.open(path) as store:
        registry = SQLiteConfigRegistry(store)
        assert [item.revision_id for item in registry.list_revisions(PROJECT)] == [winner]
        with pytest.raises(ConfigValidationError, match="revision_id already exists"):
            _create(registry, winner, 2)
        assert [item.action for item in _audit(store)] == ["config_revision.create"]



def test_stale_explicit_pin_is_rechecked_in_write_transaction(tmp_path, monkeypatch):
    path = tmp_path / "pin-race.sqlite"
    with SQLiteStore.open(path) as store, SQLiteStore.open(path) as other:
        store.create_project(PROJECT, "Fixture")
        store.create_task("fixture-task", PROJECT, "Fixture task")
        app = ApplicationBoundary(store=store)
        transport = LocalTransport(app)
        registry = app.config_registry
        other_registry = SQLiteConfigRegistry(other)
        _create(registry, "rev-1", 1)
        _create(registry, "rev-2", 2)
        registry.activate(PROJECT, "rev-1")
        initial = registry.active(PROJECT).revision_id
        create = registry.create_run_with_active_config

        def change_before_write(*args, **options):
            # The caller saw rev-1 and issued a command. Another connection
            # commits before the run's write transaction can read the pointer.
            other_registry.activate(PROJECT, "rev-2")
            return create(*args, **options)

        with monkeypatch.context() as patch:
            patch.setattr(registry, "create_run_with_active_config", change_before_write)
            response = _call(
                transport, "create_run", task_id="fixture-task", run_id="stale-run",
                config_revision_id=initial,
            )
        assert response["error"]["code"] == "config_conflict"
        assert store.fetch_one("runs", "stale-run") is None
        assert _call(transport, "create_run", task_id="fixture-task", run_id="fresh-run")["ok"]
        assert store.fetch_one("runs", "fresh-run")["config_revision_id"] == "rev-2"


def test_default_remains_a_legacy_sentinel_and_never_resolves_to_persisted_config():
    with SQLiteStore.open() as store:
        store.create_project(PROJECT, "Fixture")
        store.create_task("fixture-task", PROJECT, "Fixture task")
        store.create_run("legacy-run", PROJECT, "fixture-task")
        registry = SQLiteConfigRegistry(store)
        with pytest.raises(ConfigValidationError, match="default is reserved"):
            _create(registry, "default", 1)
        with pytest.raises(sqlite3.IntegrityError), store.transaction() as con:
            con.execute(
                """INSERT INTO project_config_revisions
                       (project_id, revision_id, version, payload_json, created_at)
                   VALUES (?, 'default', 1, '{}', '2000-01-01')""",
                (PROJECT,),
            )
        assert registry.get(PROJECT, "default") is None
        assert registry.active(PROJECT) is None
        assert store.fetch_one("runs", "legacy-run")["config_revision_id"] == "default"

        memory = ConfigRegistry()
        created = _create(memory, "default", 1)
        assert created.revision_id == "default"



def test_memory_injection_and_owner_cli():
    with SQLiteStore.open() as store:
        memory = ConfigRegistry()
        app = ApplicationBoundary(store=store, config_registry=memory)
        assert app.config_registry is memory
        _create(memory, "rev-1", 1)
        assert not SQLiteConfigRegistry(store).list_revisions(PROJECT)
    cmd = [sys.executable, "-m", "mandor_lab.config_rehearsal"]
    run = subprocess.run(cmd, capture_output=True, check=False, timeout=10)
    assert run.returncode == 0 and not run.stderr
    assert json.loads(run.stdout) == {
        "schema_version": 1, "evidence": "synthetic-only", "revisions": 2,
        "active_persisted": True, "rollback_persisted": True, "same_target_retry_is_noop": True,
        "prior_run_pin_preserved": True, "legacy_run_pin_preserved": True,
        "rollback_audit_records": 1,
        "release_decision": "HOLD", "publish_authorized": False,
        "reference_checks": {
            "initial": {"passed": True, "reason_code": None},
            "after_switch_reopen": {"passed": False, "reason_code": "secret_reference_unavailable"},
            "after_rollback_reopen": {"passed": True, "reason_code": None},
        },
    }
    assert b"fixture-config-project" not in run.stdout
    assert b"fixture-reference-a" not in run.stdout
    assert b"fixture-reference-b" not in run.stdout
    rejected = subprocess.run(
        [*cmd, "private-note"], capture_output=True, check=False, timeout=10,
    )
    assert rejected.returncode == 2 and not rejected.stderr
    assert json.loads(rejected.stdout) == {
        "evidence": "synthetic-only", "error": "invalid_arguments",
        "release_decision": "HOLD", "publish_authorized": False,
    }


@pytest.mark.parametrize(
    "config,reason",
    [
        (None, "missing_secret_reference"),
        ({}, "missing_secret_reference"),
        ({"fixture_reference": {"untrusted": True}}, "missing_secret_reference"),
        ({"fixture_reference": "outside-dummy-shape"}, "missing_secret_reference"),
        ({"fixture_reference": "fixture-reference-unlisted"}, "secret_reference_unavailable"),
    ],
)
def test_observed_reference_missing_or_unknown_fails_closed(tmp_path, config, reason):
    path = tmp_path / "reference-readiness.sqlite"
    with SQLiteStore.open(path) as store:
        store.create_project(fixture._PROJECT, "Synthetic fixture")
        if config is not None:
            transport = fixture._bound_transport(store)
            assert fixture._call(
                transport, "command", "create_config_revision",
                revision_id="incomplete", version=1, config=config,
            )["ok"]
            assert fixture._call(
                transport, "command", "activate_config", revision_id="incomplete",
            )["ok"]
    with SQLiteStore.open(path) as store:
        result = fixture._reference_check(fixture._bound_transport(store))
        assert result == {"passed": False, "reason_code": reason}


def test_other_project_available_reference_cannot_be_seen_or_used(monkeypatch):
    with SQLiteStore.open() as store:
        store.create_project(fixture._PROJECT, "Synthetic fixture")
        store.create_project(OTHER, "Synthetic neighbor")
        other = SQLiteConfigRegistry(store, bound_project_id=OTHER)
        _create(other, "other-config", 1, OTHER, {"fixture_reference": "fixture-reference-a"})
        other.activate(OTHER, "other-config")
        observed_projects = []
        observe = SQLiteConfigRegistry.active

        def record(registry, project):
            observed_projects.append(project)
            return observe(registry, project)

        monkeypatch.setattr(SQLiteConfigRegistry, "active", record)
        transport = fixture._bound_transport(store)
        denied = _call(transport, "readiness", kind="query", project=OTHER)["data"]
        assert denied["ready"] is False and denied["publish_authorized"] is False
        assert [check["reason_code"] for check in denied["checks"]] == ["evidence_unavailable"]
        assert observed_projects == []
        assert fixture._reference_check(transport) == {
            "passed": False, "reason_code": "missing_secret_reference",
        }
        assert observed_projects == [fixture._PROJECT]
