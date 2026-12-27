"""Mandor Specify CLI. Input is bounded stdin, never a URL, path expression, or command."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from mandor.plugins import PluginError, PluginPrincipal, PluginRegistry
from mandor.plugins.catalog import catalog_manifest
from mandor.plugins.cli import local_principal
from mandor.project_access import Role

from .codec import MAX_BYTES, SpecifyError, reject
from .runtime import SpecifyWorkflows


def add_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("specify", help="inspect or simulate Spec Kit workflow data",
                                 allow_abbrev=False)
    sub = parser.add_subparsers(dest="specify_action", required=True)
    for name in ("inspect", "export", "start", "status", "demo", "validate-upstream",
                 "checkpoint", "checkpoints"):
        item = sub.add_parser(name, allow_abbrev=False)
        if name == "demo":
            item.description = ("Disposable fixture only. Reads a workflow from stdin; "
                                "synthetic reviewer choices never authorize a release.")
            item.add_argument("--verdict", choices=("pause", "approve", "reject"), default="pause")
        else:
            item.add_argument("--registry", required=True, help="existing local plugin database")
            item.add_argument("--project", required=True, help="scoped project id")
            if name in {"start", "status"}:
                item.add_argument("--state", required=True, help="dedicated local preview database")
                item.add_argument("--run", required=True, help="synthetic run id")
            if name in {"checkpoint", "checkpoints"}:
                item.add_argument("--ledger", type=Path, required=True,
                                  help="existing private directory for one operator-run ledger")
                item.add_argument("--run", required=True, help="local operator acceptance run")
            if name == "checkpoint":
                item.add_argument("--artifact", type=Path, required=True,
                                  help="one local non-secret file created in the selected phase")
                item.add_argument("--step", required=True, help="phase step id from the workflow")
            if name == "start":
                item.add_argument("--config", required=True, help="opaque configuration revision")


def _stdin() -> bytes:
    if sys.stdin.isatty():
        reject("stdin_required")
    return sys.stdin.buffer.read(MAX_BYTES + 1)


def demo(read, verdict: str) -> dict:
    """Run a disposable deterministic scenario with explicitly fictional actors/data."""
    project = "fixture-project"
    access, admin = local_principal(project, management=True)
    operator = PluginPrincipal(project, "fixture-author", Role.OPERATOR)
    reviewer = PluginPrincipal(project, "fixture-reviewer", Role.REVIEWER)
    with tempfile.TemporaryDirectory(prefix="mandor-specify-") as tmp:
        root = Path(tmp)
        with PluginRegistry(root / "plugins.sqlite", access=access) as plugins:
            installed = plugins.install(admin, project, catalog_manifest("specify"), {},
                                        expected_revision=0)
            plugins.change(admin, project, "specify", "enable", expected_revision=installed.revision)
            db = root / "preview.sqlite"
            with SpecifyWorkflows(db, registry=plugins, access=access) as engine:
                run = engine.start(operator, project, "demo-run", config_revision_id="fixture-v1",
                                   read=read)
            gates = []
            while run["state"] == "PAUSED" and verdict != "pause":
                gates.append(run["current_step"])
                # Reopen the real SQLite store each time. Checks against source-defined
                # verdicts, other gates, identities and revisions stay active in the demo.
                with SpecifyWorkflows(db, registry=plugins, access=access) as engine:
                    run = engine.review(
                        reviewer, project, "demo-run", gate_id=run["current_step"],
                        expected_revision=run["revision"], fingerprint=run["fingerprint"],
                        verdict=verdict, request_key=f"demo-decision-{run['revision']}")
            return {**run, "review_mode": "fictional-reviewer", "reviewed_gates": gates}


def run(args: argparse.Namespace) -> int:
    try:
        action = args.specify_action
        if action == "demo":
            result = demo(_stdin, args.verdict)
        else:
            access, operator = local_principal(args.project)
            with (
                PluginRegistry(args.registry, access=access, read_only=True) as plugins,
                SpecifyWorkflows(getattr(args, "state", ":memory:"), registry=plugins,
                                 access=access, read_only=action != "start") as engine,
            ):
                if action in {"validate-upstream", "checkpoint", "checkpoints"}:
                    from .owner import checkpoints, validate_upstream

                    def binding() -> int:
                        return plugins.require(operator, args.project, "specify", "preview").revision

                    revision = binding()
                    obj = engine.inspect(operator, args.project, _stdin)
                    if action == "validate-upstream":
                        result = validate_upstream(obj)
                    else:
                        result = checkpoints(
                            obj, project=args.project, run=args.run, revision=revision,
                            current_revision=binding, ledger=args.ledger,
                            step=getattr(args, "step", None), artifact=getattr(args, "artifact", None),
                        )
                elif action in {"inspect", "export"}:
                    obj = engine.inspect(operator, args.project, _stdin)
                    if action == "export":
                        print(obj.export_json())
                        return 0
                    result = obj.inspect()
                elif action == "start":
                    result = engine.start(operator, args.project, args.run,
                                          config_revision_id=args.config, read=_stdin)
                elif action == "status":
                    result = engine.status(operator, args.project, args.run)
                else:
                    reject("unknown_operation")
        print(json.dumps(result, sort_keys=True))
        return 0
    except (SpecifyError, PluginError) as error:
        print(f"mandor: specify {error}", file=sys.stderr)
    except (OSError, ValueError):
        print("mandor: specify operation_failed", file=sys.stderr)
    return 1
