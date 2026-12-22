"""Exercise trusted plugin operations through the actual installed CLI outside the checkout."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from mandor.plugins.cli import local_principal
from mandor.project_access import Role


def _cli(cwd, *args, stdin=None, status=0):
    process = subprocess.run(
        [sys.executable, "-I", "-m", "mandor", "plugins", *args],
        cwd=cwd,
        env={**os.environ, "PYTHONNOUSERSITE": "1"},
        capture_output=True,
        text=True,
        input=stdin,
        timeout=15,
        check=False,
    )
    assert process.returncode == status, (process.stdout, process.stderr)
    if status == 0:
        assert not process.stderr
        return json.loads(process.stdout)
    assert not process.stdout and "Traceback" not in process.stderr
    return process.stderr


def test_scoped_cli_lifecycle_and_safe_errors(tmp_path):
    db = tmp_path / "plugins.db"
    args = ("--db", str(db), "--project", "alpha")
    catalog = _cli(tmp_path, "catalog")
    manifest = _cli(tmp_path, "describe", "fake-tracker")
    assert manifest in catalog
    assert _cli(tmp_path, *args, "list", status=1).endswith("store_unavailable\n")
    assert not db.exists()

    wrong = json.dumps(manifest | {"entry_point": "private-marker", "role": "project_admin"})
    assert (
        _cli(
            tmp_path,
            *args,
            "install",
            "fake-tracker",
            "--manifest-stdin",
            "--ref",
            "fixture_ref=fixture://tracker/ready",
            stdin=wrong,
            status=1,
        )
        == "mandor: plugin invalid_manifest\n"
    )
    assert not db.exists()
    err = _cli(
        tmp_path,
        *args,
        "install",
        "fake-tracker",
        "--ref",
        "fixture_ref=Bearer private-marker",
        status=1,
    )
    assert "private-marker" not in err and "invalid_reference" in err and not db.exists()
    binding = _cli(
        tmp_path,
        *args,
        "install",
        "fake-tracker",
        "--manifest-stdin",
        "--ref",
        "fixture_ref=fixture://tracker/ready",
        stdin=json.dumps(manifest),
    )
    assert binding["enabled"] is False and binding["revision"] == 1
    assert _cli(tmp_path, *args, "list") == [binding]
    assert "not_enabled" in _cli(tmp_path, *args, "use", "fake-tracker", "query", status=1)
    _cli(tmp_path, *args, "enable", "fake-tracker", "--expected", "1")
    result = _cli(tmp_path, *args, "use", "fake-tracker", "query")
    assert result == {
        "project_id": "alpha",
        "id": "fake-tracker",
        "capability": "query",
        "source": "local_fixture",
        "revision": 2,
        "tasks": [{"task_id": "demo-task", "state": "ready"}],
    }
    pinned = _cli(tmp_path, *args, "pin", "fake-tracker", "--run", "owner-run")
    _cli(
        tmp_path,
        *args,
        "configure",
        "fake-tracker",
        "--expected",
        "2",
        "--ref",
        "fixture_ref=fixture://tracker/empty",
    )
    assert not _cli(tmp_path, *args, "use", "fake-tracker", "query")["tasks"]
    _cli(tmp_path, *args, "rollback", "fake-tracker", "--expected", "3", "--to", "2")
    _cli(tmp_path, *args, "disable", "fake-tracker", "--expected", "4")
    removed = _cli(tmp_path, *args, "uninstall", "fake-tracker", "--expected", "5")
    assert removed["installed"] is False and removed["revision"] == 6
    assert not _cli(tmp_path, *args, "list")
    assert _cli(tmp_path, *args, "inspect", "fake-tracker") == removed
    page = _cli(tmp_path, *args, "audit", "--after", "1", "--limit", "2")
    assert [(r["action"], r["sequence"]) for r in page] == [("enable", 2), ("pin", 3)]
    assert all(r["project_id"] == "alpha" and r["actor_id"] == "local-operator" for r in page)
    assert _cli(tmp_path, *args, "snapshot", "fake-tracker", "--run", "owner-run") == pinned
    assert "unknown_plugin" in _cli(tmp_path, "describe", "private-marker", status=1)
    assert "private-marker" not in _cli(
        tmp_path, *args, "use", "fake-tracker", "private-marker", status=1
    )


def test_local_composition_is_not_a_request_role_selector():
    _, reader = local_principal("fixture")
    _, administrator = local_principal("fixture", management=True)
    assert reader.role is Role.OPERATOR
    assert administrator.role is Role.PROJECT_ADMIN
    assert reader.project_id == administrator.project_id == "fixture"
