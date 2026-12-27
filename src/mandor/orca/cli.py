"""Operator CLI: no dynamic adapter loading, arbitrary commands, or automatic live probes."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .contract import OrcaError, Scope, doc, mapping
from .local import Desktop, owned_path, read_file
from .service import OrcaObserver


def add_parser(commands: argparse._SubParsersAction) -> None:
    group = commands.add_parser(
        "orca", help="inspect the read-only Orca workspace adapter", allow_abbrev=False
    )
    sub = group.add_subparsers(dest="orca_command", required=True)
    sub.add_parser("demo", help="run the disposable offline workspace demo", allow_abbrev=False)
    sub.add_parser(
        "doctor", help="check the local binding without contacting Orca", allow_abbrev=False
    )
    snap = sub.add_parser(
        "snapshot", help="inspect an operator-supplied recorded snapshot", allow_abbrev=False
    )
    snap.add_argument("file", type=Path, help="bounded local snapshot file")
    status = sub.add_parser(
        "status", help="opt in to a bounded local desktop probe", allow_abbrev=False
    )
    status.add_argument(
        "--allow-local-read", action="store_true", help="allow the local read-only CLI probe"
    )

    handoff = sub.add_parser(
        "agent-handoff", help="join this desktop to a private completed agent receipt",
        allow_abbrev=False,
    )
    handoff.add_argument("--allow-local-read", action="store_true")
    handoff.add_argument("--provider", choices=("codex", "claude", "grok"), required=True)
    handoff.add_argument("--run-key", required=True)
    handoff.add_argument("--file", required=True, help="relative reviewed Git blob path")
    handoff.add_argument("--source-sha256", required=True)
    handoff.add_argument("--receipt", type=Path, required=True)
    handoff.add_argument("--artifact", type=Path, required=True)


def _operator_config_path() -> Path:
    if os.name != "posix":
        raise OrcaError("platform_unsupported")
    import pwd

    # Do not trust HOME, XDG_CONFIG_HOME, CWD, request data or a workspace manifest here.
    return Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".config" / "mandor" / "orca.json"


def _load(path: Path) -> tuple[Scope, Path, Desktop | None]:
    from .contract import _path

    config = doc(read_file(path, limit=16384, private=True))
    if (
        set(config) - {"schema", "scope", "registry", "desktop"}
        or type(config.get("schema")) is not int
        or config["schema"] != 1
    ):
        raise OrcaError("invalid_binding")
    values = mapping(config.get("scope"))
    if set(values) != {
        "project",
        "repo_id",
        "repo_root",
        "worktree_root",
        "runtime_id",
        "primary_head",
    }:
        raise OrcaError("invalid_binding")
    scope = Scope(**values)
    state = Path(_path(config.get("registry")))
    if state.is_relative_to(scope.repo_root) or state.is_relative_to(scope.worktree_root):
        raise OrcaError("unsafe_binding")
    owned_path(state, directory=False)
    desktop = None
    if "desktop" in config:
        settings = mapping(config["desktop"])
        if set(settings) != {"profile", "executable"}:
            raise OrcaError("invalid_binding")
        desktop = Desktop(Path(_path(settings["executable"])), Path(_path(settings["profile"])))
    return scope, state, desktop


def run(args: argparse.Namespace) -> int:
    from mandor.plugins import PluginError, PluginRegistry
    from mandor.plugins.cli import local_principal

    try:
        if args.orca_command == "demo":
            from .demo import demo

            print(json.dumps(demo(), sort_keys=True))
            return 0
        scope, db, desktop = _load(_operator_config_path())
        access, principal = local_principal(scope.project)
        with PluginRegistry(db, access=access, read_only=True) as registry:
            observer = OrcaObserver(registry, principal, scope, desktop=desktop)
            if args.orca_command == "doctor":
                result = observer.doctor()
            elif args.orca_command == "snapshot":
                result = observer.workspace_snapshot(args.file.absolute())
            elif args.orca_command == "agent-handoff":
                from .handoff import Selection

                selected = Selection(args.provider, args.run_key, args.file, args.source_sha256,
                                     args.receipt, args.artifact)
                result = observer.handoff(selected, allow_local_read=args.allow_local_read)
            elif args.orca_command == "status":
                result = observer.local_status(allow_local_read=args.allow_local_read)
            else:
                raise OrcaError("invalid_command")
    except PluginError:
        reason = "plugin_denied"
    except OrcaError as exc:
        reason = str(exc)
    except (OSError, ValueError, TypeError, RuntimeError, KeyError):
        reason = "invalid_binding"
    else:
        print(json.dumps(result, sort_keys=True))
        return 0
    print(json.dumps({"schema": 1, "error": reason, "publish_authorized": False}), file=sys.stderr)
    return 1
