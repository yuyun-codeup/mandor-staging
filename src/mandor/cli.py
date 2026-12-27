"""Command-line boundary for the installed Mandor package."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from importlib import metadata
from typing import Never


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse's default message echoes unknown input into logs.
        self.print_usage(sys.stderr)
        self.exit(2, "mandor: invalid arguments; use --help for supported commands\n")


def _run_smoke() -> int:
    try:
        from mandor.config_rehearsal import rehearse

        output = json.dumps(rehearse(), sort_keys=True)
    except Exception:  # noqa: BLE001 - keep raw fixture diagnostics out of the public CLI
        print("mandor: synthetic configuration smoke failed; release remains HOLD", file=sys.stderr)
        return 1
    print(output)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; help and version never load or execute the fixture."""
    parser = _Parser(prog="mandor", description="Mandor local tooling.", allow_abbrev=False)
    parser.add_argument("--version", action="store_true", help="show the installed package version")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser(
        "smoke",
        help="run a disposable SQLite configuration fixture",
        description="Rehearse a configuration switch and rollback using synthetic data only.",
        allow_abbrev=False,
    )
    from mandor import (
        claude_cli,
        codex_cli,
        grok_review,
        owner_backup,
        owner_task_cli,
        provider_pilot,
        sandbox_cli,
    )
    from mandor.artifacts import sandbox_s3
    from mandor.orca import cli as orca
    from mandor.owner_test import cli as owner_test
    from mandor.plugins import cli as plugins
    from mandor.runners import owner_process
    from mandor.specify import cli as specify

    grok_review.add_parser(commands)
    claude_cli.add_parser(commands)
    owner_test.add_parser(commands)
    owner_backup.add_parser(commands)
    owner_task_cli.add_parser(commands)
    owner_process.add_parser(commands)
    sandbox_cli.add_parser(commands)
    orca.add_parser(commands)
    provider_pilot.add_parser(commands)
    plugins.add_parser(commands)
    sandbox_s3.add_parser(commands)
    specify.add_parser(commands)
    codex_cli.add_parser(commands)
    args = parser.parse_args(argv)

    if args.version:
        if args.command is not None:
            parser.error("--version does not take a command")
        try:
            installed = metadata.version("mandor")
        except metadata.PackageNotFoundError:
            print("mandor: installed package metadata unavailable", file=sys.stderr)
            return 1
        print(f"mandor {installed}")
        return 0
    if args.command == "grok-review":
        return grok_review.run(args)
    if args.command == "claude":
        return claude_cli.run(args)
    if args.command == "owner-test":
        return owner_test.run(args)
    if args.command == "owner-backup":
        return owner_backup.run(args)
    if args.command == "owner-task":
        return owner_task_cli.run(args)
    if args.command == "managed-process":
        return owner_process.run(args)
    if args.command == "sandbox":
        return sandbox_cli.run(args)
    if args.command == "storage-sandbox":
        return sandbox_s3.run(args)
    if args.command == "codex":
        return codex_cli.run(args)
    if args.command == "smoke":
        return _run_smoke()
    if args.command == "orca":
        return orca.run(args)
    if args.command == "provider-pilot":
        return provider_pilot.run(args)
    if args.command == "plugins":
        return plugins.run(args)
    if args.command == "specify":
        return specify.run(args)
    parser.print_help()
    return 0
