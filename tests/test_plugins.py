"""Project-local plugin operations, persisted pins, non-execution and data-only inputs."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from mandor.plugins import (
    PluginError,
    PluginManifest,
    PluginPrincipal,
    PluginRegistry,
    list_catalog,
)
from mandor.plugins.catalog import FAKE_TRACKER, catalog_manifest
from mandor.plugins.models import parse_json
from mandor.plugins.tracker import query_fake_tracker
from mandor.project_access import ProjectAccessController, Role

READY = {"fixture_ref": "fixture://tracker/ready"}
EMPTY = {"fixture_ref": "fixture://tracker/empty"}
PLUGIN = "fake-tracker"
ADMIN = PluginPrincipal("alpha", "maintainer", Role.PROJECT_ADMIN)
WORKER = PluginPrincipal("alpha", "reader", Role.WORKER)
OTHER = PluginPrincipal("bravo", "maintainer", Role.PROJECT_ADMIN)


@pytest.fixture
def access():
    controller = ProjectAccessController()
    for project in ("alpha", "bravo"):
        controller.register_project(project)
    return controller


@pytest.fixture
def registry(tmp_path, access):
    with PluginRegistry(tmp_path / "registry.db", access=access) as repo:
        yield repo


def test_discover_use_suspend_configure_rollback_and_retain_after_reinstall(tmp_path, access):
    path = tmp_path / "registry.db"
    assert FAKE_TRACKER in list_catalog()
    manifest = PluginManifest.from_dict(parse_json(json.dumps(FAKE_TRACKER.safe_dict())))
    with PluginRegistry(path, access=access) as repo:
        assert repo.list(WORKER, "alpha") == ()
        installed = repo.install(ADMIN, "alpha", manifest, READY)
        assert installed.revision == 1 and not installed.safe_dict()["enabled"]
        with pytest.raises(PluginError, match="not_enabled"):
            query_fake_tracker(repo, WORKER, "alpha")
        enabled = repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=1)
        result = query_fake_tracker(repo, WORKER, "alpha")
        assert result["revision"] == 2 and result["tasks"] == [
            {"task_id": "demo-task", "state": "ready"}
        ]
        pin = repo.pin(WORKER, "alpha", "run-a", PLUGIN)
        assert pin == enabled
        assert repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=2) == enabled
        changed = repo.change(
            ADMIN, "alpha", PLUGIN, "configure", expected_revision=2, config=EMPTY
        )
        assert changed.revision == 3 and query_fake_tracker(repo, WORKER, "alpha")["tasks"] == []
        paused = repo.change(ADMIN, "alpha", PLUGIN, "disable", expected_revision=3)
        assert paused.revision == 4
        restored = repo.change(
            ADMIN, "alpha", PLUGIN, "rollback", expected_revision=4, target_revision=2
        )
        assert (
            restored.revision == 5
            and restored.state == "disabled"
            and dict(restored.config) == READY
        )
        with pytest.raises(PluginError, match="not_enabled"):
            repo.require(WORKER, "alpha", PLUGIN, "query")
        removed = repo.change(ADMIN, "alpha", PLUGIN, "uninstall", expected_revision=5)
        assert removed.revision == 6 and not removed.safe_dict()["installed"]
        assert repo.list(WORKER, "alpha") == ()
    with PluginRegistry(path, access=access) as repo:
        assert repo.snapshot(WORKER, "alpha", "run-a", PLUGIN) == pin
        assert repo.pin(WORKER, "alpha", "run-a", PLUGIN) == pin
        with pytest.raises(PluginError, match="not_enabled"):
            repo.pin(WORKER, "alpha", "run-b", PLUGIN)
        with pytest.raises(PluginError, match="revision_conflict"):
            repo.install(ADMIN, "alpha", manifest, EMPTY)
        again = repo.install(ADMIN, "alpha", manifest, EMPTY, expected_revision=6)
        assert again.state == "disabled" and again.revision == 7
        assert repo.list(WORKER, "alpha") == (again,)
        assert repo.snapshot(WORKER, "alpha", "run-a", PLUGIN) == pin
        assert repo.snapshot(WORKER, "alpha", "run-a", PLUGIN).config != again.config
        # Read DTO excludes reference names/values, role/actor and execution handles.
        assert set(again.safe_dict()) == {
            "project_id",
            "id",
            "kind",
            "plugin_api",
            "version",
            "revision",
            "capabilities",
            "enabled",
            "installed",
        }


@pytest.mark.parametrize(
    "change",
    [
        {"plugin_api": True},
        {"plugin_api": 2},
        {"plugin_api": 0},
        {"id": []},
        {"id": "https://invalid"},
        {"id": "a" * 49},
        {"kind": "external"},
        {"version": "1.0.0+script"},
        {"capabilities": []},
        {"capabilities": ["query", "query"]},
        {"capabilities": ["q"] * 9},
        {"capabilities": [False]},
        {"capabilities": "query"},
        {"required_config": ["password"]},
        {"required_config": ["file/path_ref"]},
        {"entry_point": "arbitrary.module"},
        {"command": ["run"]},
        {"role": "project_admin"},
    ],
)
def test_manifest_is_bounded_typed_and_never_imports_input(change):
    with pytest.raises(PluginError):
        PluginManifest.from_dict(FAKE_TRACKER.safe_dict() | change)


@pytest.mark.parametrize(
    "bad",
    [
        '{"id":"a","id":"b"}',
        b"\xff",
        "a" * 4097,
        "[" * 1200 + "]" * 1200,
        "☀" * 1800,
    ],
)
def test_manifest_input_rejects_shadowed_oversized_or_invalid_json(bad):
    with pytest.raises(PluginError, match="invalid_manifest"):
        parse_json(bad)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"fixture_ref": 0},
        {"fixture_ref": "file:///etc/passwd"},
        {"fixture_ref": "https://not-an-adapter.invalid"},
        {"fixture_ref": "TOKEN=private-example"},
        {"fixture_ref": ["fixture://tracker/empty"]},
        {"fixture_ref": "fixture://tracker/empty", "secret": "not-a-reference"},
    ],
)
def test_only_declared_reference_catalog_values_can_be_saved(registry, bad):
    with pytest.raises(PluginError, match="invalid_reference"):
        registry.install(ADMIN, "alpha", FAKE_TRACKER, bad)
    assert registry.list(WORKER, "alpha") == ()


def test_missing_duplicate_conflict_capabilities_and_strict_versions(registry):
    with pytest.raises(PluginError, match="unknown_plugin"):
        catalog_manifest("arbitrary.entrypoint")
    with pytest.raises(PluginError, match="unknown_plugin"):
        registry.install(ADMIN, "alpha", replace(FAKE_TRACKER, id="unreviewed"), READY)
    with pytest.raises(PluginError, match="manifest_mismatch"):
        registry.install(ADMIN, "alpha", replace(FAKE_TRACKER, capabilities=("publish",)), READY)
    registry.install(ADMIN, "alpha", FAKE_TRACKER, READY)
    with pytest.raises(PluginError, match="already_installed"):
        registry.install(ADMIN, "alpha", FAKE_TRACKER, EMPTY)
    for version in (True, -1, 0, 1.0, 2**63):
        with pytest.raises(PluginError, match="invalid_revision"):
            registry.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=version)
    with pytest.raises(PluginError, match="revision_conflict"):
        registry.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=21)
    registry.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=1)
    with pytest.raises(PluginError, match="capability_denied"):
        registry.require(WORKER, "alpha", PLUGIN, "publish")
    with pytest.raises(PluginError, match="revision_not_found"):
        registry.change(ADMIN, "alpha", PLUGIN, "rollback", expected_revision=2, target_revision=99)
    with pytest.raises(PluginError, match="invalid_operation"):
        registry.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=2, config=EMPTY)
    assert registry.inspect(WORKER, "alpha", PLUGIN).revision == 2


def test_only_trusted_project_role_can_manage_or_read_its_own_scope(registry):
    for who in (WORKER, None, PluginPrincipal("unknown", "actor", Role.PROJECT_ADMIN)):
        with pytest.raises(PluginError, match="access_denied"):
            registry.install(who, "alpha", FAKE_TRACKER, READY)
    with pytest.raises(PluginError, match="access_denied"):
        PluginPrincipal("alpha", "actor", "project_admin")
    with pytest.raises(PluginError, match="invalid_scope"):
        PluginPrincipal("github_pat_example", "actor", Role.PROJECT_ADMIN)
    registry.install(ADMIN, "alpha", FAKE_TRACKER, READY)
    registry.install(OTHER, "bravo", FAKE_TRACKER, EMPTY)
    for actor, project in ((ADMIN, "alpha"), (OTHER, "bravo")):
        registry.change(actor, project, PLUGIN, "enable", expected_revision=1)
        registry.pin(actor, project, "same-run", PLUGIN)
    assert query_fake_tracker(registry, OTHER, "bravo")["tasks"] == []
    assert len(query_fake_tracker(registry, WORKER, "alpha")["tasks"]) == 1
    assert registry.snapshot(OTHER, "bravo", "same-run", PLUGIN).project_id == "bravo"
    for forbidden in (
        lambda: registry.list(WORKER, "bravo"),
        lambda: registry.inspect(WORKER, "bravo", PLUGIN),
        lambda: registry.pin(WORKER, "bravo", "same-run", PLUGIN),
        lambda: registry.snapshot(WORKER, "bravo", "same-run", PLUGIN),
        lambda: registry.require(WORKER, "bravo", PLUGIN, "query"),
        lambda: registry.change(WORKER, "alpha", PLUGIN, "uninstall", expected_revision=2),
        lambda: registry.install(ADMIN, "bravo", FAKE_TRACKER, EMPTY),
    ):
        with pytest.raises(PluginError, match="access_denied"):
            forbidden()


def test_read_only_or_wrong_database_never_creates_repairs_or_writes(tmp_path, access):
    path = tmp_path / "wrong.db"
    with pytest.raises(PluginError, match="store_unavailable"):
        PluginRegistry(path, access=access, read_only=True)
    assert not path.exists()
    with sqlite3.connect(path) as database:
        database.execute("CREATE TABLE existing(payload TEXT)")
        database.execute("INSERT INTO existing VALUES ('unchanged')")
    original = path.read_bytes()
    with pytest.raises(PluginError, match="unrecognized_store"):
        PluginRegistry(path, access=access)
    assert path.read_bytes() == original
    other = tmp_path / "plugins.db"
    with PluginRegistry(other, access=access) as repo:
        repo.install(ADMIN, "alpha", FAKE_TRACKER, READY)
    before = other.read_bytes()
    with PluginRegistry(other, access=access, read_only=True) as reader:
        assert len(reader.list(WORKER, "alpha")) == 1
        with pytest.raises(PluginError, match="read_only"):
            reader.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=1)
    assert other.read_bytes() == before
    alias = tmp_path / "alias.db"
    alias.symlink_to(other)
    with pytest.raises(PluginError, match="untrusted_store"):
        PluginRegistry(alias, access=access)


def test_compare_and_set_is_atomic_across_independent_connections(tmp_path: Path, access):
    db = tmp_path / "plugins.db"
    with PluginRegistry(db, access=access) as repo:
        repo.install(ADMIN, "alpha", FAKE_TRACKER, READY)
    started = threading.Barrier(2)

    def enable():
        with PluginRegistry(db, access=access) as repo:
            started.wait(timeout=5)
            try:
                return repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=1).revision
            except PluginError as error:
                return error.reason

    with ThreadPoolExecutor(2) as pool:
        result = [future.result(timeout=8) for future in [pool.submit(enable), pool.submit(enable)]]
    assert set(result) == {2, "revision_conflict"}
    with PluginRegistry(db, access=access, read_only=True) as reader:
        assert [(r.action, r.revision) for r in reader.audit(ADMIN, "alpha")] == [
            ("install", 1),
            ("enable", 2),
        ]


def test_committed_audit_is_private_project_scoped_paginated_and_persistent(tmp_path, access):
    db = tmp_path / "plugins.db"
    auditor = PluginPrincipal("alpha", "inspector", Role.AUDITOR)
    with PluginRegistry(db, access=access) as repo:
        repo.install(ADMIN, "alpha", FAKE_TRACKER, READY)
        repo.install(OTHER, "bravo", FAKE_TRACKER, EMPTY)
        with pytest.raises(PluginError, match="access_denied"):
            repo.change(WORKER, "alpha", PLUGIN, "enable", expected_revision=1)
        with pytest.raises(PluginError, match="revision_conflict"):
            repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=8)
        repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=1)
        repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=2)
        repo.pin(WORKER, "alpha", "private-run-marker", PLUGIN)
        repo.pin(WORKER, "alpha", "private-run-marker", PLUGIN)
        repo.change(ADMIN, "alpha", PLUGIN, "configure", expected_revision=2, config=EMPTY)
        repo.change(ADMIN, "alpha", PLUGIN, "rollback", expected_revision=3, target_revision=2)
        repo.change(ADMIN, "alpha", PLUGIN, "disable", expected_revision=4)
        repo.change(ADMIN, "alpha", PLUGIN, "uninstall", expected_revision=5)
    with PluginRegistry(db, access=access, read_only=True) as reader:
        records = reader.audit(auditor, "alpha")
        assert [(r.sequence, r.action, r.revision) for r in records] == [
            (1, "install", 1),
            (2, "enable", 2),
            (3, "pin", 2),
            (4, "configure", 3),
            (5, "rollback", 4),
            (6, "disable", 5),
            (7, "uninstall", 6),
        ]
        assert all(r.project_id == "alpha" and r.plugin_id == PLUGIN for r in records)
        assert (records[2].actor_id, records[2].role) == ("reader", "worker")
        assert (records[0].actor_id, records[0].role) == ("maintainer", "project_admin")
        assert records[2:4] == reader.audit(auditor, "alpha", after=2, limit=2)
        assert [r.sequence for r in reader.audit(OTHER, "bravo")] == [1]
        assert "private-run-marker" not in repr(records) and "fixture://" not in repr(records)
        with pytest.raises(PluginError, match="access_denied"):
            reader.audit(auditor, "bravo")
        with pytest.raises(PluginError, match="access_denied"):
            reader.audit(WORKER, "alpha")
        for bad in (0, True, -1, 101):
            with pytest.raises(PluginError, match="invalid_limit"):
                reader.audit(auditor, "alpha", limit=bad)


@pytest.mark.parametrize("action", ["install", "enable", "pin"])
def test_refused_audit_insert_rolls_back_mutation_after_reopen(tmp_path, access, action):
    db = tmp_path / "plugins.db"
    with PluginRegistry(db, access=access) as repo:
        if action != "install":
            repo.install(ADMIN, "alpha", FAKE_TRACKER, READY)
        if action == "pin":
            repo.change(ADMIN, "alpha", PLUGIN, "enable", expected_revision=1)
        before = repo.audit(ADMIN, "alpha")
        original = repo.list(ADMIN, "alpha")
        # A real SQLite write failure after the binding or pin has already been inserted.
        with sqlite3.connect(db) as injected:
            injected.execute(
                "CREATE TRIGGER unavailable_audit BEFORE INSERT ON plugin_audit "
                "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"
            )
        with pytest.raises(PluginError, match="store_unavailable"):
            if action == "install":
                repo.install(ADMIN, "alpha", FAKE_TRACKER, READY)
            elif action == "enable":
                repo.change(ADMIN, "alpha", PLUGIN, action, expected_revision=1)
            else:
                repo.pin(WORKER, "alpha", "new-run", PLUGIN)
    with PluginRegistry(db, access=access, read_only=True) as reader:
        assert reader.list(ADMIN, "alpha") == original
        assert reader.audit(ADMIN, "alpha") == before
        with pytest.raises(PluginError, match="pin_not_found"):
            reader.snapshot(ADMIN, "alpha", "new-run", PLUGIN)


def test_error_after_audit_and_mutation_creates_no_success_record(tmp_path, access, monkeypatch):
    db = tmp_path / "plugins.db"
    with PluginRegistry(db, access=access) as repo:
        record = repo._record_audit

        def fail_before_commit(*args):
            record(*args)
            raise sqlite3.OperationalError("fixture abort after durable writes, before commit")

        monkeypatch.setattr(repo, "_record_audit", fail_before_commit)
        with pytest.raises(PluginError, match="store_unavailable"):
            repo.install(ADMIN, "alpha", FAKE_TRACKER, READY)
    with PluginRegistry(db, access=access, read_only=True) as reader:
        assert reader.list(WORKER, "alpha") == reader.audit(ADMIN, "alpha") == ()
