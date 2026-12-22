"""Exercise Mandor CLI, persistent plugin lifecycle, and disposable owner demo."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from mandor import cli as main_cli
from mandor.orca import cli
from mandor.orca.contract import Scope
from mandor.plugins import PluginRegistry, catalog_manifest
from mandor.plugins.cli import local_principal


def test_installed_entrypoints_without_checkout_or_network(tmp_path):
    for cmd in (
        [sys.executable, "-I", "-m", "mandor"],
        [str(Path(sys.executable).parent / "mandor")],
    ):
        run = subprocess.run(
            [*cmd, "orca", "demo"], check=False, cwd=tmp_path, capture_output=True, timeout=8
        )
        assert run.returncode == 0, run.stderr
        out = json.loads(run.stdout)
        assert out["source"] == "synthetic_fixture" and out["desktop_contacted"] is False
        assert out["publish_authorized"] is False
        assert [(r["primary"], r["status"]) for r in out["worktrees"]] == [(True, "in-review")]
    assert not list(tmp_path.iterdir())


def test_operator_cli_requires_installed_enabled_observer(tmp_path, monkeypatch, capsys):
    project = "test-one"
    state = tmp_path / "plugins.db"
    scope = Scope(project, "r1", "/fixture/repository", "/fixture/trees", "rt-one", "a" * 40)
    config = tmp_path / "orca.json"
    config.write_text(json.dumps({"schema": 1, "scope": asdict(scope), "registry": str(state)}))
    config.chmod(0o600)
    monkeypatch.setattr(cli, "_operator_config_path", lambda: config)
    access, admin = local_principal(project, management=True)
    with PluginRegistry(state, access=access) as registry:
        installed = registry.install(admin, project, catalog_manifest("orca"), {})
        assert main_cli.main(["orca", "doctor"]) == 1
        assert "plugin_denied" in capsys.readouterr().err
        registry.change(admin, project, "orca", "enable", expected_revision=installed.revision)
        assert main_cli.main(["orca", "doctor"]) == 0
        diagnosis = json.loads(capsys.readouterr().out)
        assert diagnosis["runtime"] == "not_probed" and diagnosis["plugin"] == "enabled"
        assert main_cli.main(["orca", "status"]) == 1
        assert "local_read_not_authorized" in capsys.readouterr().err
        assert main_cli.main(["orca", "status", "--allow-local-read"]) == 1
        assert "desktop_not_configured" in capsys.readouterr().err
        assert main_cli.main(["orca", "snapshot", str(tmp_path / "PRIVATE")]) == 1
        error = capsys.readouterr().err
        assert "path_unavailable" in error and "PRIVATE" not in error
    config.chmod(0o644)
    assert main_cli.main(["orca", "doctor"]) == 1
    assert "unsafe_path" in capsys.readouterr().err
