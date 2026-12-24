"""Create an explicit, disposable ReUI + Specify owner preview.

The command creates three independent sealed SQLite stores for the same synthetic
project and run. It never opens an existing path, modifies user data, contacts a
provider, or enables an authority-bearing dashboard operation.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing, suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor.dashboard.snapshot import SealedSnapshot, Unavailable
from mandor.plugins import PluginPrincipal, PluginRegistry, catalog_manifest
from mandor.project_access import ProjectAccessController, Role
from mandor.specify.runtime import SpecifyWorkflows
from mandor.storage.sqlite import SQLiteStore

PROJECT = "private-owner-scope"
RUN = "private-paused-run"
STORE_NAMES = ("core.sqlite", "plugins.sqlite", "specify.sqlite")

# This is a bounded, provider-neutral workflow. It is deliberately a local
# fixture, not a request to the upstream Specify CLI or to any external agent.
WORKFLOW_YAML = """\
schema_version: "1.0"
workflow:
  id: "speckit"
  name: "Full SDD Cycle"
  version: "1.0.2"
  author: "GitHub"
  description: "Runs specify → plan → tasks → implement with review gates"

requires:
  # Gate verdict inputs require CLI 0.15.1 or later.
  speckit_version: ">=0.15.1"
  integrations:
    # The four commands below (specify, plan, tasks, implement) are core
    # spec-kit commands provided by every integration. The list here is an
    # advisory, non-exhaustive compatibility hint following the documented
    # any: [...] schema -- it is NOT a closed set. The workflow runs
    # against any integration the project was initialized with, including
    # ones not listed below, as long as that integration provides the four
    # core commands referenced in steps.
    any:
      - "alquimia"
      - "claude"
      - "copilot"
      - "gemini"
      - "opencode"

inputs:
  spec:
    type: string
    required: true
    prompt: "Describe what you want to build"
  integration:
    type: string
    default: "auto"
    prompt: "Integration (auto uses the project default)"
  speckit_review_spec_verdict:
    type: string
    default: ""
  speckit_review_plan_verdict:
    type: string
    default: ""

steps:
  - id: specify
    command: speckit.specify
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"

  - id: review-spec
    type: gate
    verdict_input: speckit_review_spec_verdict
    message: "Review the generated spec before planning."
    options: [approve, reject]
    on_reject: abort

  - id: plan
    command: speckit.plan
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"

  - id: review-plan
    type: gate
    verdict_input: speckit_review_plan_verdict
    message: "Review the plan before generating tasks."
    options: [approve, reject]
    on_reject: abort

  - id: tasks
    command: speckit.tasks
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"

  - id: implement
    command: speckit.implement
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"
"""


def _trusted_parent(parent: Path) -> None:
    info = parent.stat()
    if info.st_mode & 0o022 or (
        hasattr(os, "getuid") and info.st_uid != os.getuid()
    ):
        raise Unavailable


def _seal_copy(source: Path, destination: Path) -> None:
    """Make a closed rollback-format copy and then make it immutable."""
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(destination)) as copy,
    ):
        original.backup(copy)
        if copy.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise Unavailable
        if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise Unavailable
        if copy.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise Unavailable
    destination.chmod(0o400)
    SealedSnapshot(destination)


def _build_core(path: Path) -> None:
    """Build a synthetic core store with one owner and one foreign project."""
    with SQLiteStore.open(path) as store:
        for project, runs in (
            (PROJECT, (RUN, "private-unmatched")),
            ("private-other-scope", ("private-foreign-run",)),
        ):
            store.create_project(project, "Synthetic owner preview")
            task = f"{project}-task"
            store.create_task(task, project, "Synthetic owner preview task")
            for run_id in runs:
                store.create_run(
                    run_id,
                    project,
                    task,
                    workflow_id="feature",
                    state="running",
                )


def _build_plugin_and_specify(
    registry_path: Path,
    workflow_path: Path,
) -> None:
    """Persist an enabled Specify binding and its paused local workflow state."""
    access = ProjectAccessController()
    access.register_project(PROJECT)
    admin = PluginPrincipal(PROJECT, "local-admin", Role.PROJECT_ADMIN)
    operator = PluginPrincipal(PROJECT, "local-operator", Role.OPERATOR)
    with PluginRegistry(registry_path, access=access) as plugins:
        plugins.install(admin, PROJECT, catalog_manifest("specify"), {})
        plugins.change(admin, PROJECT, "specify", "enable", expected_revision=1)
        with SpecifyWorkflows(
            workflow_path,
            registry=plugins,
            access=access,
        ) as engine:
            started = engine.start(
                operator,
                PROJECT,
                RUN,
                config_revision_id="private-config",
                read=lambda: WORKFLOW_YAML,
            )
    if (
        started["state"] != "PAUSED"
        or started["current_step"] != "review-spec"
        or started["release_decision"] != "HOLD"
        or started["publish_authorized"] is not False
    ):
        raise Unavailable


def _publish(sealed: Path, destination: Path) -> tuple[Path, os.stat_result]:
    """Publish exactly one newly-created hardlink, preserving the sealed inode."""
    try:
        os.link(sealed, destination, follow_symlinks=False)
        identity = os.lstat(destination)
        if not stat.S_ISREG(identity.st_mode) or stat.S_IMODE(identity.st_mode) != 0o400:
            raise Unavailable
    except BaseException:
        with suppress(OSError):
            destination.unlink()
        raise
    return destination, identity


def create_joined_sample(output_dir: Path) -> Path:
    """Create a new 0700 directory containing three 0400 sealed stores."""
    candidate = Path(output_dir).absolute()
    parent = candidate.parent.resolve(strict=True)
    _trusted_parent(parent)
    destination = parent / candidate.name
    try:
        os.mkdir(destination, 0o700)
    except (FileExistsError, OSError):
        raise Unavailable from None
    published: list[tuple[Path, os.stat_result]] = []
    try:
        # Refuse a replacement race before touching any output.
        info = os.lstat(destination)
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
            raise Unavailable
        with TemporaryDirectory(prefix=".joined-build-", dir=destination) as raw:
            workspace = Path(raw)
            workspace.chmod(0o700)
            source_core = workspace / "core-source.sqlite"
            source_plugins = workspace / "plugins-source.sqlite"
            source_specify = workspace / "specify-source.sqlite"
            _build_core(source_core)
            _build_plugin_and_specify(source_plugins, source_specify)
            for source, name in zip(
                (source_core, source_plugins, source_specify),
                STORE_NAMES,
                strict=True,
            ):
                sealed = workspace / f"{name}.sealed"
                _seal_copy(source, sealed)
                published.append(_publish(sealed, destination / name))
        # The temporary hardlink has now gone away, so each final store has one link.
        for name in STORE_NAMES:
            final = destination / name
            SealedSnapshot(final)
            if any(
                (destination / f"{name}{suffix}").exists()
                for suffix in ("-wal", "-shm", "-journal")
            ):
                raise Unavailable
    except BaseException:
        for path, identity in published:
            with suppress(OSError):
                if os.path.samestat(os.lstat(path), identity):
                    path.unlink()
        with suppress(OSError):
            destination.rmdir()
        raise
    return destination


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error("use --output-dir with a new local destination")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        prog="python -m mandor.dashboard.joined_sample",
        description="Create a synthetic, sealed ReUI + Specify owner preview.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="new directory for core.sqlite, plugins.sqlite and specify.sqlite",
    )
    args = parser.parse_args(argv)
    try:
        create_joined_sample(args.output_dir)
    except (OSError, ValueError, sqlite3.Error, Unavailable):
        print(
            "Joined sample not created: use a new directory inside a trusted local parent.",
            file=sys.stderr,
        )
        return 2
    print(
        "Created synthetic ReUI + Specify stores (local-only, sealed, publish disabled): "
        "core.sqlite, plugins.sqlite, specify.sqlite"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
