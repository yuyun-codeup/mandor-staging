"""Same-user local operator interface for the bundled plugin catalog."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from mandor.project_access import ProjectAccessController, Role

from . import live
from .catalog import catalog_manifest, checked_config, list_catalog, operational_profile
from .models import PluginError, PluginManifest, PluginPrincipal, parse_json, scope_id
from .registry import PluginRegistry

_MANAGEMENT = {"install", "configure", "enable", "disable", "uninstall", "rollback"}


def local_principal(
    project_id: str,
    *,
    management: bool = False,
    auditing: bool = False,
) -> tuple[ProjectAccessController, PluginPrincipal]:
    """Same-user, explicitly selected LOCAL store only. Not an authentication mechanism for a server."""
    project = scope_id(project_id)
    access = ProjectAccessController()
    access.register_project(project)
    role = Role.PROJECT_ADMIN if management else (Role.AUDITOR if auditing else Role.OPERATOR)
    return access, PluginPrincipal(project, "local-operator", role)


def add_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        "plugins",
        help="manage trusted local adapters",
        allow_abbrev=False,
        description="Discover trusted builtins and manage them in an operator-owned local store.",
    )
    parser.add_argument("--db", help="dedicated plugin SQLite file in a trusted directory")
    parser.add_argument("--project", help="local project scope")
    actions = parser.add_subparsers(dest="plugin_action", required=True)
    live.add_parser(actions)
    for name, description in (
        ("catalog", "list bundled adapters"),
        ("profile", "show runtime, dependencies, effect and opt-in requirements"),
        ("describe", "show a bundled manifest"),
        ("list", "list installed plugins"),
        ("admission", "read a project-bound historical admission (not proof of execution)"),
        ("audit", "read a page of committed plugin mutations in this project"),
        ("inspect", "inspect a current binding"),
        ("install", "register disabled, optionally verifying a manifest from stdin"),
        ("configure", "replace the reference-only configuration"),
        ("enable", "enable an adapter"),
        ("disable", "disable an adapter"),
        ("uninstall", "remove the binding, keeping historical pins"),
        ("rollback", "restore an earlier configuration without changing enablement"),
        ("pin", "pin this binding for a run"),
        ("snapshot", "read an immutable run pin"),
        ("use", "use the local fake tracker's query capability"),
    ):
        sub = actions.add_parser(name, help=description, allow_abbrev=False)
        if name not in {"catalog", "list", "audit"}:
            sub.add_argument("plugin_id", metavar="PLUGIN")
        if name == "audit":
            sub.add_argument(
                "--after", type=int, default=0, help="exclusive project-local sequence"
            )
            sub.add_argument("--limit", type=int, default=50, help="maximum records (1-100)")
        if name in _MANAGEMENT:
            sub.add_argument(
                "--expected",
                type=int,
                required=name != "install",
                default=0,
                help="current revision (use 0 for first install)",
            )
        if name in {"install", "configure"}:
            sub.add_argument(
                "--ref",
                action="append",
                default=[],
                metavar="NAME=REF",
                help="a reference declared by this bundled adapter (repeat per field)",
            )
        if name == "install":
            sub.add_argument(
                "--manifest-stdin",
                action="store_true",
                help="validate supplied JSON against the exact bundled manifest",
            )
        if name == "rollback":
            sub.add_argument("--to", type=int, required=True, help="prior configured revision")
        if name in {"pin", "snapshot", "admission"}:
            sub.add_argument("--run", required=True, help="opaque local run id")
        if name == "use":
            sub.add_argument("capability", metavar="CAPABILITY")


def _refs(pairs: list[str]) -> dict[str, str]:
    if len(pairs) > 8:
        raise PluginError("invalid_reference")
    result = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or len(pair) > 128 or name in result:
            raise PluginError("invalid_reference")
        result[name] = value
    return result


def _dispatch(args: argparse.Namespace) -> object:
    action = args.plugin_action
    if action == "catalog":
        return [item.safe_dict() for item in list_catalog()]
    if action == "profile":
        return operational_profile(args.plugin_id)
    if action == "describe":
        return catalog_manifest(args.plugin_id).safe_dict()
    if not args.db or not args.project:
        raise PluginError("store_and_project_required")

    manifest = None
    if action == "install":
        manifest = catalog_manifest(args.plugin_id)
        checked_config(manifest, _refs(args.ref))
        if args.manifest_stdin:
            candidate = PluginManifest.from_dict(parse_json(sys.stdin.buffer.read(4097)))
            if candidate != manifest:
                raise PluginError("manifest_mismatch")

    access, who = local_principal(
        args.project, management=action in _MANAGEMENT, auditing=action in {"audit", "admission"}
    )
    read_only = action not in _MANAGEMENT and action not in {"pin", "invoke"}
    with PluginRegistry(
        args.db, access=access, read_only=read_only, create=action == "install"
    ) as registry:
        project = who.project_id
        if action == "audit":
            return [
                entry.safe_dict()
                for entry in registry.audit(who, project, after=args.after, limit=args.limit)
            ]
        if action == "list":
            return [item.safe_dict() for item in registry.list(who, project)]
        plugin = args.plugin_id
        if action == "admission":
            return registry.admission(who, project, args.run, plugin)
        if action == "invoke":
            try:
                return live.invoke_pinned(registry, who, project, args.run, plugin,
                                          expected_revision=args.revision, args=args)
            except PluginError:
                raise
            except KeyboardInterrupt:
                raise PluginError("interrupted_check_native_receipt") from None
            except Exception:  # noqa: BLE001 - sanitize provider, source and environment diagnostics.
                raise PluginError("adapter_denied_or_unknown_check_native_receipt") from None
        if action == "install":
            return registry.install(
                who, project, manifest, _refs(args.ref), expected_revision=args.expected
            ).safe_dict()
        if action == "inspect":
            return registry.inspect(who, project, plugin).safe_dict()
        if action == "use":
            if plugin != "fake-tracker" or args.capability != "query":
                raise PluginError("capability_denied")
            from .tracker import query_fake_tracker

            return query_fake_tracker(registry, who, project)
        if action in {"pin", "snapshot"}:
            command = registry.pin if action == "pin" else registry.snapshot
            return command(who, project, args.run, plugin).safe_dict()
        return registry.change(
            who,
            project,
            plugin,
            action,
            expected_revision=args.expected,
            config=_refs(args.ref) if action == "configure" else None,
            target_revision=args.to if action == "rollback" else None,
        ).safe_dict()


def run(args: argparse.Namespace) -> int:
    try:
        result = _dispatch(args)
    except PluginError as error:
        print(f"mandor: plugin {error.reason}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print("mandor: plugin store_unavailable", file=sys.stderr)
        return 1
    if isinstance(result, live.InvocationResult):
        print(json.dumps({"admission": result.admission, "receipt": result.receipt}, sort_keys=True))
        return result.exit_code
    print(json.dumps(result, sort_keys=True))
    return 0
