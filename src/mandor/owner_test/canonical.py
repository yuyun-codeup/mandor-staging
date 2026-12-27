"""Join the operator journey to one durable Mandor task; never reroute a paid attempt."""

from __future__ import annotations

import fcntl
import hashlib
import os
import stat
import sys
from argparse import Namespace
from contextlib import contextmanager
from pathlib import Path

from mandor.sandbox_config import read_json, write_new_json
from mandor.sandbox_review import digest

from . import steps
from .session import HOLD, need, private_dir, result, run_key, sha

PLUGINS = {
    "codex": ("codex-cli", "review"),
    "claude": ("claude-code", "propose_test"),
    "grok": ("grok", "review"),
}


def _route(args, pins):
    """Save only nonsecret private paths; a second state/registry must not charge again."""
    root = args.session
    seal = root / "canonical-route.json"
    common = {"selection_sha256": digest(pins), "run_id": run_key(pins)}
    if args.step == "canonical-enqueue":
        private_dir(args.state_dir)
        for file in (args.registry, args.account_file):
            need(file.is_absolute() and file.resolve(strict=True) == file, "unsafe_route")
        need(type(args.plugin_revision) is int and args.plugin_revision > 0, "invalid_revision")
        route = {
            **common,
            "state_dir": str(args.state_dir),
            "state_identity": _directory_identity(args.state_dir),
            "registry": str(args.registry),
            "account_file": str(args.account_file),
            "revision": args.plugin_revision,
        }
        if seal.exists():
            need(read_json(seal) == route, "canonical_route_already_pinned")
    else:
        route = read_json(seal)
    need(
        set(route)
        == {*common, "state_dir", "state_identity", "registry", "account_file", "revision"}
        and route.get("state_identity") == _directory_identity(Path(route["state_dir"]))
        and all(route.get(k) == v for k, v in common.items())
        and type(route["revision"]) is int
        and route["revision"] > 0,
        "canonical_route_mismatch",
    )
    return route


@contextmanager
def _setup_lock(session: Path):
    fd = os.open(session, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _directory_identity(directory: Path):
    p = private_dir(directory)
    stat = p.stat()
    return digest([str(p), stat.st_dev, stat.st_ino])


def import_existing(args, pins):
    # External import vs wizard-owned dispatch is a *session-wide* choice. SQLite
    # idempotency cannot prevent a second charge in a different registry/state tree.
    seal = args.session / "canonical-import.json"
    with _setup_lock(args.session):
        need(pins["execution_mode"] == "canonical", "direct_route_only")
        selector = {
            "selection_sha256": digest(pins),
            "state_identity": _directory_identity(args.state_dir),
        }
        if seal.exists():
            need(read_json(seal) == selector, "canonical_import_origin_differs")
        route = args.session / "canonical-route.json"
        if route.exists():
            local = read_json(route)
            need(
                local["selection_sha256"] == digest(pins)
                and Path(local["state_dir"]) == args.state_dir
                and local.get("state_identity") == selector["state_identity"],
                "canonical_import_outside_route",
            )
        from .cli import status

        need(
            status(args.session, pins)["steps"]["source_actions"]
            == "provider_observation_succeeded",
            "source_actions_not_verified",
        )
        # Validate a real completed graph before reserving the read-only origin.
        # Then synchronously commit the origin before ever creating partial result files.
        verified = steps.canonical_inputs(args, pins)
        if not seal.exists():
            write_new_json(seal, selector)
            fd = os.open(args.session, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return steps.canonical(args, pins, verified=verified)


def operation(args, pins):
    if args.step != "canonical-enqueue":
        return _operation(args, pins)
    with _setup_lock(args.session):
        if not (args.session / "canonical-route.json").exists():
            need(
                not any(
                    (args.session / k).exists()
                    for k in ("coding.json", "canonical.json", "canonical-import.json")
                ),
                "completed_or_imported_task_cannot_be_redispatched",
            )
        return _operation(args, pins)


def _verify_tool(path: Path, provider: str):
    # Use the exact native release pins. Do not run any process or inspect credentials.
    if provider == "codex":
        from mandor.codex_runtime import native_asset

        _, n, expected = native_asset()
    else:
        from mandor import claude_cli

        pin = claude_cli.PINS.get((claude_cli.platform.system(), claude_cli.platform.machine()))
        need(pin is not None, "unsupported_claude_binary")
        n, expected = pin
    need(
        path.is_absolute() and path.parent.resolve(strict=True) == path.parent,
        "unverified_native_tool",
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(f.fileno())
        need(stat.S_ISREG(meta.st_mode) and meta.st_size == n, "unverified_native_tool")
        h = hashlib.sha256()
        remaining = n
        while remaining:
            block = f.read(min(remaining, 1 << 20))
            need(bool(block), "unverified_native_tool")
            h.update(block)
            remaining -= len(block)
        need(not f.read(1) and h.hexdigest() == expected, "unverified_native_tool")


def _preflight(pins, route):
    # Reuse the canonical selector and registry policy, including credential binding.
    # These are all reads. The native scheduler rechecks them under its own transaction.
    from mandor import owner_task, owner_task_cli
    from mandor.plugins.cli import local_principal
    from mandor.plugins.registry import PluginRegistry

    local = Namespace(
        project=pins["target"]["project_id"],
        run=run_key(pins),
        provider=pins["provider"],
        plugin_revision=route["revision"],
        state_dir=Path(route["state_dir"]),
        registry=Path(route["registry"]),
        account_file=Path(route["account_file"]),
        checkout=Path(pins["checkout"]),
        commit=pins["target"]["head_sha"],
        file=pins["file"],
        sha256=pins["input_sha256"],
        model=pins["model"],
    )
    access, who = local_principal(local.project)
    with PluginRegistry(local.registry, access=access, create=False, read_only=True) as reg:
        owner_task_cli._validate_pin(reg, who, local)
        plugin = PLUGINS[local.provider][0]
        binding = reg.snapshot(who, local.project, local.run, plugin)
        need(
            dict(binding.config).get("mode_ref") == "policy://operator/consent",
            "plugin_not_operator_enabled",
        )
        selected = owner_task_cli._selection(local, verify_key=True)
        owner_task_cli._no_previous_admission(reg, selected)
        need(
            owner_task.bound_status(local.state_dir, selected)["attempt_state"] == "pending",
            "attempt_not_pending",
        )


def _operation(args, pins):
    from .cli import status

    need(pins["execution_mode"] == "canonical", "direct_route_only")
    seen = status(args.session, pins)
    need(
        seen["steps"]["source_actions"] == "provider_observation_succeeded",
        "source_actions_not_verified",
    )
    action = args.step.removeprefix("canonical-")
    need(action in {"enqueue", "execute", "reconcile"}, "unexpected_operation")
    provider = pins["provider"]
    route = _route(args, pins)
    argv = [
        "owner-task",
        action,
        "--state-dir",
        route["state_dir"],
        "--registry",
        route["registry"],
        "--account-file",
        route["account_file"],
        "--plugin-revision",
        route["revision"],
        "--project",
        pins["target"]["project_id"],
        "--run",
        run_key(pins),
        "--provider",
        provider,
        "--model",
        pins["model"],
        "--checkout",
        pins["checkout"],
        "--commit",
        pins["target"]["head_sha"],
        "--file",
        pins["file"],
        "--sha256",
        pins["input_sha256"],
    ]
    if (args.session / "coding.json").exists():
        # A prior completed import or interrupted receipt write cannot be treated as pending.
        prior = _verified(args, pins, Path(route["state_dir"]))
        return {
            "state": "existing_canonical_review_verified",
            "artifact_sha256": prior["artifact_sha256"],
            "attempt_state": "succeeded",
            "gate_state": "waiting",
            "new_provider_calls": 0,
            **HOLD,
        }
    if action == "execute":
        from mandor.owner_task import read_status

        current = read_status(Path(route["state_dir"]), pins["target"]["project_id"], run_key(pins))
        if current["attempt_state"] != "pending":
            if current["attempt_state"] == "succeeded":
                args.state_dir = Path(route["state_dir"])
                steps.canonical(args, pins)
            return current
        need(
            args.allow_github_read
            and args.allow_provider
            and args.accept_cost
            and args.share_file
            and args.confirm_sha256 == pins["input_sha256"],
            "paid_data_consent_required",
        )
        if provider == "grok":
            need(args.tool is None, "grok_uses_official_https_only")
        else:
            need(args.tool is not None and args.tool.is_absolute(), "explicit_native_tool_required")
            _verify_tool(args.tool, provider)
            argv += ["--archive" if provider == "codex" else "--binary", args.tool]
        _preflight(pins, route)
        steps.check_issue(args.session, pins, read_remote=True)
        argv += ["--allow-provider", "--share-file", "--accept-cost"]
        # Even if the canonical DB is later replaced at the same pathname, this
        # session will not pay twice. If response is lost use read-only reconcile.
        admission = {
            "selection_sha256": digest(pins),
            "route_sha256": digest(route),
            "attempt_id": current["attempt_id"],
            "may_have_been_sent": True,
        }
        path = args.session / "canonical-admission.json"
        try:
            write_new_json(path, admission)
        except FileExistsError:
            need(read_json(path) == admission, "canonical_attempt_changed")
            return {
                "state": "unknown",
                "next": "canonical-reconcile",
                "new_provider_calls": 0,
                **HOLD,
            }
        fd = os.open(args.session, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    # The canonical scheduler owns the only reservation. Never retry a model on an ambiguous response.
    report = steps.invoke(argv, allowed=(0, 3))
    need(
        report["source"] == "mandor_canonical_owner_task"
        and report["project_id"] == pins["target"]["project_id"]
        and report["run_id"] == run_key(pins)
        and report["plugin_revision"] == route["revision"]
        and report["provider"] == provider
        and report["commit_sha"] == pins["target"]["head_sha"]
        and report["decision"] == "HOLD"
        and all(report[k] is False for k in HOLD),
        "canonical_scope_mismatch",
    )
    if action == "enqueue" and not (args.session / "canonical-route.json").exists():
        # Bad revisions/account files are correctable without creating a fresh session.
        write_new_json(args.session / "canonical-route.json", route)
        dirfd = os.open(args.session, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    if report["attempt_state"] == "succeeded":
        args.state_dir = Path(route["state_dir"])
        steps.canonical(args, pins)
    return report


def _verified(args, pins, directory):
    """Read actual scoped state and bytes again, and compare with the original imported witness."""
    from mandor.owner_task import export_review, read_status

    need(pins["execution_mode"] == "canonical", "direct_route_only")
    project, run = pins["target"]["project_id"], run_key(pins)
    prior = read_json(args.session / "canonical.json")
    native = read_json(args.session / "coding.json")
    valid, data = result(args.session, pins)
    row = read_status(directory, project, run)
    n2, data2 = export_review(directory, project, run)
    need(
        row["source"] == "mandor_canonical_owner_task"
        and all(
            row[k] == prior[k]
            for k in (
                "run_id",
                "attempt_id",
                "step_id",
                "task_id",
                "receipt_sha256",
                "artifact_sha256",
                "plugin_revision",
            )
        )
        and row["run_id"] == run
        and row["project_id"] == project
        and row["provider"] == pins["provider"]
        and row["commit_sha"] == pins["target"]["head_sha"]
        and row["input_sha256"] == pins["input_sha256"]
        and row["model"] == pins["model"]
        and row["receipt_sha256"] == digest(native)
        and row["artifact_sha256"] == valid["artifact_sha256"]
        and data2 == data
        and n2 == native
        and row["task_state"] == "review"
        and row["attempt_state"] == row["step_state"] == "succeeded"
        and row["run_state"] == "running"
        and row["gate_state"] == "waiting"
        and row["decision"] == "HOLD"
        and all(row[k] is False for k in HOLD)
        and prior["selection_sha256"] == digest(pins),
        "canonical_graph_or_bytes_differ",
    )
    return prior


def desk(args, pins):
    from mandor.dashboard.model import Dashboard
    from mandor.owner_task_desk import seal
    from mandor.project_access import Role

    private_dir(args.state_dir)
    need(args.assets.is_absolute() and args.assets.is_dir(), "absolute_assets_directory_required")
    prior = _verified(args, pins, args.state_dir)
    readonly = seal(args.state_dir, pins["target"]["project_id"], run_key(pins), args.output)
    need(
        readonly["source"] == "sealed_canonical_owner_task"
        and readonly["artifact_sha256"] == prior["artifact_sha256"]
        and readonly["attempt_state"] == "succeeded"
        and all(readonly[k] is False for k in HOLD),
        "sealed_result_drift",
    )
    model = Dashboard(args.output, pins["target"]["project_id"], Role.AUDITOR, os.urandom(32))
    for view, state in (("runs", "running"), ("tasks", "review"), ("attempts", "succeeded")):
        rows = model.records(view)
        need(
            not rows["has_next"] and len(rows["items"]) == 1 and rows["items"][0]["state"] == state,
            "canonical_projection_mismatch",
        )
    witness = {
        "state": "sealed_canonical_graph_read_back",
        "selection_sha256": digest(pins),
        "canonical_sha256": digest(prior),
        "artifact_sha256": prior["artifact_sha256"],
        "browser_launched": False,
        **HOLD,
    }
    steps._latest(args.session / "canonical-desk.json", witness)
    return {
        **witness,
        "argv": [
            sys.executable,
            "-m",
            "mandor.dashboard",
            "--database",
            str(args.output),
            "--project",
            pins["target"]["project_id"],
            "--role",
            "auditor",
            "--assets",
            str(args.assets),
        ],
    }


def restore(args, pins):
    """Verify a real restored tree, independently reopen it; never restore over a live source."""
    need(
        pins["execution_mode"] == "canonical" and sha(args.manifest_sha256),
        "invalid_restore_selection",
    )
    original = read_json(args.session / "canonical.json")
    need(args.confirm_artifact == original["artifact_sha256"], "review_artifact_first")
    private_dir(args.archive)
    private_dir(args.restored)
    out = steps.invoke(
        [
            "owner-backup",
            "verify",
            "--archive",
            args.archive,
            "--manifest-sha256",
            args.manifest_sha256,
            "--project",
            pins["target"]["project_id"],
            "--run",
            run_key(pins),
            "--commit",
            pins["target"]["head_sha"],
            "--artifact-sha256",
            args.confirm_artifact,
            "--restored",
            args.restored,
        ]
    )
    expected = {
        "schema": "mandor.owner-backup-result.v1",
        "operation": "verify",
        "project": pins["target"]["project_id"],
        "run": run_key(pins),
        "commit": pins["target"]["head_sha"],
        "manifest_sha256": args.manifest_sha256,
        "artifact_sha256": args.confirm_artifact,
        "fresh_reopen_verified": True,
        "provider_used": False,
        "decision": "HOLD",
        **HOLD,
    }
    need(
        all(type(out.get(k)) is type(v) and out[k] == v for k, v in expected.items())
        and sha(out.get("graph_sha256")),
        "invalid_restore",
    )
    checked = _verified(args, pins, args.restored)
    witness = {
        "state": "fresh_disposable_restore_read_back",
        "selection_sha256": digest(pins),
        "canonical_sha256": digest(checked),
        "artifact_sha256": checked["artifact_sha256"],
        "manifest_sha256": args.manifest_sha256,
        "graph_sha256": out["graph_sha256"],
        "new_provider_calls": 0,
        "staging_rehearsal_proven": False,
        **HOLD,
    }
    steps._latest(args.session / "canonical-restore.json", witness)
    return witness
