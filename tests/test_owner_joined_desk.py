"""Join the actual persisted Mandor, plugin and Specify stores through the desk read model."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from mandor.dashboard.attachments import Attachments
from mandor.dashboard.model import Dashboard
from mandor.plugins import PluginPrincipal, PluginRegistry, catalog_manifest
from mandor.project_access import ProjectAccessController, Role
from mandor.specify.runtime import SpecifyWorkflows
from mandor.storage.sqlite import SQLiteStore

FIXTURE = Path(__file__).parent / "fixtures/specify/workflow.yml"


def _seal_copy(source: Path, dest: Path) -> Path:
    # Both ends are owned disposable files: never chmod, convert, or checkpoint a live input.
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(dest)) as copy,
    ):
        original.backup(copy)
        assert copy.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    dest.chmod(0o400)
    return dest


def _files(directory):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in directory.iterdir()
    }


def _observed(desk):
    return [
        desk.records("runs", ref=row["ref"])["items"][0]["specify"]
        for row in desk.records("runs")["items"]
    ]


def test_only_enabled_matching_project_and_run_expose_six_reopened_states(tmp_path):
    core, registry, workflows = (
        tmp_path / name for name in ("core.sqlite", "registry.sqlite", "flow.sqlite")
    )
    sealed = tmp_path / "snapshots"
    sealed.mkdir()
    own, other, run = "private-owner-scope", "private-other-scope", "private-paused-run"
    with SQLiteStore.open(core) as store:
        for project, runs in ((own, (run, "private-unmatched")), (other, ("private-foreign-run",))):
            store.create_project(project, "private-label")
            task = f"{project}-task"
            store.create_task(task, project, "private-title")
            for rid in runs:
                store.create_run(rid, project, task, workflow_id="feature", state="running")

    access = ProjectAccessController()
    access.register_project(own)
    admin = PluginPrincipal(own, "local-admin", Role.PROJECT_ADMIN)
    operator = PluginPrincipal(own, "local-operator", Role.OPERATOR)
    with PluginRegistry(registry, access=access) as plugins:
        plugins.install(admin, own, catalog_manifest("specify"), {})
        plugins.change(admin, own, "specify", "enable", expected_revision=1)
        with SpecifyWorkflows(workflows, registry=plugins, access=access) as engine:
            started = engine.start(
                operator, own, run, config_revision_id="private-config", read=FIXTURE.read_bytes
            )
            assert started["state"] == "PAUSED" and started["current_step"] == "review-spec"
            assert started["release_decision"] == "HOLD" and started["publish_authorized"] is False

    core_copy = _seal_copy(core, sealed / "core.sqlite")
    reg_copy = _seal_copy(registry, sealed / "enabled.sqlite")
    flow_copy = _seal_copy(workflows, sealed / "workflows.sqlite")
    with PluginRegistry(registry, access=access) as plugins:
        plugins.change(admin, own, "specify", "disable", expected_revision=2)
    denied_copy = _seal_copy(registry, sealed / "disabled.sqlite")
    before = _files(sealed)
    desk = Dashboard(
        core_copy,
        own,
        Role.OPERATOR,
        bytes(range(32)),
        attachments=Attachments(reg_copy, flow_copy),
    )
    assert desk.overview()["plugins"] == {
        "state": "connected",
        "items": [{"name": "specify", "enabled": True, "revision": 2}],
    }
    rows = _observed(desk)
    expected = {
        "state": "observed",
        "run_state": "PAUSED",
        "evidence": "synthetic_only",
        "steps": ["SIMULATED", "PAUSED", "PENDING", "PENDING", "PENDING", "PENDING"],
    }
    assert len(rows) == 2 and expected in rows and {"state": "unavailable"} in rows
    assert _observed(replace(desk, project=other)) == [{"state": "unavailable"}]
    disabled = replace(desk, attachments=Attachments(denied_copy, flow_copy))
    assert _observed(disabled) == [{"state": "unavailable"}, {"state": "unavailable"}]
    assert all(
        marker not in json.dumps(rows)
        for marker in ("private-", "review-spec", "Describe what", "speckit.", "fixture_ref")
    )
    assert _files(sealed) == before  # no sidecars, writes, or changes to any attached data
