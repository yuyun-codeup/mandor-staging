"""Disposable operator demo. Does not inspect or invoke any installed desktop."""

from __future__ import annotations

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor.plugins import PluginRegistry, catalog_manifest
from mandor.plugins.cli import local_principal

from .contract import CAPABILITY, VERSION, Scope
from .service import OrcaObserver


def demo() -> dict[str, object]:
    project, repo_id, runtime_id = "orca-demo", "fixture-repo", "fixture-runtime"
    head = "a" * 40
    scope = Scope(project, repo_id, "/fixture/repo", "/fixture/trees", runtime_id, head)

    def envelope(result: dict[str, object]) -> dict[str, object]:
        return {"id": "fixture", "ok": True, "result": result, "_meta": {"runtimeId": runtime_id}}

    sample = {
        "schema": 1,
        "project_id": project,
        "captured_at": int(time.time()),
        "status": envelope(
            {
                "target": {"kind": "local"},
                "app": {"running": True, "desktopWindowStatus": "available"},
                "runtime": {
                    "runtimeId": runtime_id,
                    "appVersion": VERSION,
                    "reachable": True,
                    "state": "ready",
                    "connectionState": "connected",
                    "capabilities": [CAPABILITY],
                },
                "graph": {"state": "ready"},
            }
        ),
        "repo": envelope({"repo": {"id": repo_id, "path": scope.repo_root, "kind": "git"}}),
        "listing": envelope(
            {
                "hostScope": {"hostIds": ["local"], "omittedHostIds": []},
                "totalCount": 1,
                "truncated": False,
                "worktrees": [
                    {
                        "id": f"{repo_id}::{scope.repo_root}",
                        "repoId": repo_id,
                        "hostId": "local",
                        "isArchived": False,
                        "workspaceStatus": "in-review",
                        "git": {
                            "path": scope.repo_root,
                            "head": head,
                            "isMainWorktree": True,
                            "isBare": False,
                        },
                    }
                ],
            }
        ),
    }
    with TemporaryDirectory(prefix="mandor-orca-demo-") as name:
        base = Path(name).resolve()
        db = base / "plugins.sqlite3"
        access, admin = local_principal(project, management=True)
        with PluginRegistry(db, access=access) as state:
            installed = state.install(admin, project, catalog_manifest("orca"), {})
            state.change(admin, project, "orca", "enable", expected_revision=installed.revision)
        snapshot = base / "snapshot.json"
        snapshot.write_text(json.dumps(sample), encoding="utf-8")
        access, operator = local_principal(project)
        with PluginRegistry(db, access=access, read_only=True) as state:
            observation = OrcaObserver(state, operator, scope).workspace_snapshot(snapshot)
    return {**observation, "source": "synthetic_fixture", "desktop_contacted": False}
