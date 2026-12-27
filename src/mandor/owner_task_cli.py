"""Explicit owner-time consent and closed dispatch for a single canonical sandbox task."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

from mandor import owner_task as tasks
from mandor.orca.local import owned_path, read_file
from mandor.plugins import PluginError, PluginRegistry
from mandor.plugins.catalog import catalog_manifest
from mandor.plugins.cli import local_principal
from mandor.plugins.models import scope_id
from mandor.sandbox_config import write_new_json

_NAMES = {
    "codex": "MANDOR_CODEX_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "grok": "MANDOR_XAI_API_KEY",
}


def _key(project, provider, nonce):
    token = os.environ.get(_NAMES[provider], "")
    if not 12 <= len(token) <= 2048 or any(not 32 < ord(c) < 127 for c in token):
        raise tasks.OwnerError("dedicated_credential_required")
    return hmac.new(
        token.encode(), tasks.encode(["mandor-owner-v1", project, provider, nonce]), hashlib.sha256
    ).hexdigest()


def _bind(args):
    scope_id(args.project)
    owned_path(args.account_file.parent, directory=True, private=True)
    nonce = secrets.token_hex(32)
    record = {
        "schema": 1,
        "project": args.project,
        "provider": args.provider,
        "nonce": nonce,
        "local_binding": _key(args.project, args.provider, nonce),
    }
    write_new_json(args.account_file, record)
    tasks._sync(args.account_file.parent)
    return {"credential_bound_locally": True, "provider_called": False}


def _location(path: Path, *, directory, private=False):
    target = owned_path(path, directory=directory, private=private)
    info = target.lstat()
    if not directory and info.st_nlink != 1:
        raise tasks.OwnerError("unsafe_file")
    return tasks.digest(tasks.encode([str(target), info.st_dev, info.st_ino]))


def _selection(args, *, verify_key):
    from mandor.codex_source import git_blob

    info = json.loads(read_file(args.account_file, limit=2048, private=True))
    if (
        set(info) != {"schema", "project", "provider", "nonce", "local_binding"}
        or type(info["schema"]) is not int
        or info["schema"] != 1
        or info["project"] != args.project
        or info["provider"] != args.provider
        or not tasks._DIGEST.fullmatch(info["nonce"])
        or not tasks._DIGEST.fullmatch(info["local_binding"])
    ):
        raise tasks.OwnerError("wrong_credential_reference")
    for private in (args.state_dir, args.registry, args.account_file):
        if private.is_relative_to(args.checkout):
            raise tasks.OwnerError("private_state_must_be_outside_checkout")
    if verify_key and not hmac.compare_digest(
        _key(args.project, args.provider, info["nonce"]), info["local_binding"]
    ):
        raise tasks.OwnerError("wrong_credential_binding")
    selection = tasks.Selection(
        args.project,
        args.run,
        args.provider,
        args.model,
        args.commit,
        args.sha256,
        args.file,
        args.plugin_revision,
        _location(args.checkout, directory=True),
        _location(args.registry, directory=False, private=True),
        tasks.digest(tasks.encode(info)),
    )
    git_blob(args.checkout, args.commit, args.file, args.sha256)
    return selection


def _validate_pin(reg, who, s, *, history_only=False):
    plugin = tasks._PROFILES[s.provider]
    manifest = catalog_manifest(plugin)
    pinned = reg.snapshot(who, s.project, s.run, plugin)
    if (
        pinned.manifest != manifest
        or pinned.revision != s.plugin_revision
        or pinned.state != "enabled"
    ):
        raise tasks.OwnerError("wrong_historical_pin")
    if history_only:
        return
    try:
        reg.live_pin(who, s.project, s.run, plugin, s.plugin_revision)
    except PluginError as exc:
        if exc.reason == "offline_only":
            raise tasks.OwnerError("offline_plugin_not_eligible_for_owner_task") from None
        raise


def _verify_admission(reg, s, receipt):
    from mandor.plugins.provenance import receipt_scope_sha256

    _, auditor = local_principal(s.project, auditing=True)
    plugin = tasks._PROFILES[s.provider]
    admission = reg.admission(auditor, s.project, s.run, plugin)
    if (
        admission.get("source") != "local_plugin_admission"
        or admission.get("project_id") != s.project
        or admission.get("run_key") != s.run
        or admission.get("plugin_id") != plugin
        or admission.get("revision") != s.plugin_revision
        or admission.get("publish_authorized") is not False
        or admission.get("release_authorized") is not False
        or not admission.get("receipt_scope_sha256")
        or admission["receipt_scope_sha256"] != receipt_scope_sha256(plugin, receipt)
    ):
        raise tasks.OwnerError("native_evidence_has_no_matching_admission")


def _native_dir(root, selection, *, create=False):
    with tasks._store(root) as store, store.transaction() as c:
        slot = tasks._bound(c, selection)["native_slot"]
    if (
        not isinstance(slot, str)
        or len(slot) != 32
        or any(ch not in "0123456789abcdef" for ch in slot)
    ):
        raise tasks.OwnerError("native_reservation_missing")
    target = root / ("provider-" + selection.provider + "-" + slot)
    if create:
        # A fresh unpredictable store prevents attaching a preceding direct native invocation.
        target.mkdir(mode=0o700, exist_ok=False)
        tasks._sync(root)
    owned_path(target, directory=True, private=True)
    return target


def _no_previous_admission(reg, selection):
    _, auditor = local_principal(selection.project, auditing=True)
    try:
        reg.admission(
            auditor, selection.project, selection.run, tasks._PROFILES[selection.provider]
        )
    except PluginError as exc:
        if exc.reason != "admission_not_found":
            raise
    else:
        raise tasks.OwnerError("existing_plugin_admission_not_a_new_canonical_task")


def _native_args(args, state):
    shared = {"project": args.project, "run_key": args.run, "state_dir": state, "model": args.model}
    if args.provider == "codex":
        if args.archive is None or args.binary is not None:
            raise tasks.OwnerError("codex_archive_required")
        return argparse.Namespace(
            **shared,
            checkout=args.checkout,
            commit=args.commit,
            file=args.file,
            sha256=args.sha256,
            archive=args.archive,
            allow_provider=True,
            share_file=True,
            accept_cost=True,
            codex_action="run",
        )
    if args.provider == "claude":
        if args.binary is None or args.archive is not None or args.model != "haiku":
            raise tasks.OwnerError("claude_native_binary_and_haiku_required")
        return argparse.Namespace(
            **shared,
            repo=args.checkout,
            head=args.commit,
            file=args.file,
            source_sha256=args.sha256,
            binary=args.binary,
            allow_provider=True,
            share_file=True,
            accept_estimated_cost=True,
            claude_action="run",
        )
    if args.archive is not None or args.binary is not None:
        raise tasks.OwnerError("grok_is_api_only")
    return argparse.Namespace(
        **shared,
        repo=args.checkout,
        commit=args.commit,
        revision=args.commit,
        source=args.file,
        sha256=args.sha256,
        confirm_sha256=args.sha256,
        allow_paid_source_upload=True,
        operation="run",
        attempt=1,
    )


def _native_artifact(root, s):
    state = _native_dir(root, s)
    if s.provider == "codex":
        from mandor.codex_cli import load_receipt

        owned_path(state / "codex.sqlite", directory=False, private=True)
        with tempfile.TemporaryDirectory(dir=root, prefix="receipt-export-") as name:
            output = Path(name) / "review.txt"
            receipt = load_receipt(
                argparse.Namespace(state_dir=state, project=s.project, run_key=s.run, output=output)
            )
            content = read_file(output, limit=16384, private=True)
        return receipt, content
    if s.provider == "claude":
        name = "claude-" + hashlib.sha256(json.dumps([s.project, s.run]).encode()).hexdigest()
        file = "proposal.txt"
    else:
        name = hashlib.sha256((f"grok\x00{s.project}\x00{s.run}").encode()).hexdigest()
        file = "review.txt"
    where = owned_path(state / name, directory=True, private=True)
    return (
        json.loads(read_file(where / "receipt.json", limit=8192, private=True)),
        read_file(where / file, limit=16384, private=True),
    )


def _dispatch(args):
    if args.action == "bind-credential":
        return _bind(args)
    if args.action == "seal-desk":
        from mandor.owner_task_desk import seal

        return seal(args.state_dir, args.project, args.run, args.output)
    if args.action == "status":
        return tasks.read_status(args.state_dir, args.project, args.run)
    execute = args.action == "execute"
    if execute and not (args.allow_provider and args.share_file and args.accept_cost):
        raise tasks.OwnerError("provider_file_and_cost_consent_required")
    # An inactive or foreign plugin cannot cause a credential/source read.
    _location(args.registry, directory=False, private=True)
    access, who = local_principal(args.project)
    with PluginRegistry(args.registry, access=access, create=False, read_only=not execute) as reg:
        _validate_pin(reg, who, args, history_only=args.action == "reconcile")
        s = _selection(args, verify_key=execute)
        if args.action == "enqueue":
            return tasks.enqueue(args.state_dir, s)
        if args.action == "reconcile":
            snapshot = tasks.observe_after_restart(args.state_dir, s)
            if snapshot["attempt_state"] != "unknown":
                return snapshot
            try:
                receipt, content = _native_artifact(args.state_dir, s)
            except (OSError, ValueError, TypeError):
                # No matching native record is not evidence of non-execution.
                return snapshot
            _verify_admission(reg, s, receipt)
            return tasks.reconcile(args.state_dir, s, receipt, content)
        # Explicitly resolve bundled entry point before reserving. Never fallback to a fake runner.
        from mandor.plugins.live import invoke_pinned

        old = tasks.bound_status(args.state_dir, s)
        if old["attempt_state"] != "pending":
            return old
        _no_previous_admission(reg, s)
        native = _native_args(args, args.state_dir)
        with tasks._store(args.state_dir, write=True) as store:
            fence = tasks.claim(store, s, now=tasks._now())
            try:
                native.state_dir = _native_dir(args.state_dir, s, create=True)
                _validate_pin(reg, who, s)

                def before_provider_effect():
                    _validate_pin(reg, who, s)
                    with store.transaction() as c:
                        tasks._fence(c, s, old["attempt_id"], fence, tasks._now())

                before_provider_effect()
                native._check_owner_fence = before_provider_effect
                result = invoke_pinned(
                    reg,
                    who,
                    s.project,
                    s.run,
                    tasks._PROFILES[s.provider],
                    expected_revision=s.plugin_revision,
                    args=native,
                )
                if (
                    result.exit_code != 0
                    or result.admission.get("reused") is not False
                    or result.receipt.get("replayed") is True
                ):
                    raise tasks.OwnerError("native_outcome_uncertain")
                receipt, content = _native_artifact(args.state_dir, s)
                for key in (
                    "run_key",
                    "project_id",
                    "commit_sha",
                    "input_sha256",
                    "artifact_sha256",
                ):
                    if result.receipt.get(key) != receipt.get(key):
                        raise tasks.OwnerError("native_observation_mismatch")
                _verify_admission(reg, s, receipt)
                tasks.complete(store, args.state_dir, s, fence, receipt, content)
            except Exception:  # noqa: BLE001 - uncertain provider outcomes must never retry.
                tasks.unknown(store, s, fence, tasks._now())
    return tasks.read_status(args.state_dir, s.project, s.run)


def add_parser(commands):
    root = commands.add_parser(
        "owner-task", help="one owner-authorized canonical coding task", allow_abbrev=False
    )
    actions = root.add_subparsers(dest="action", required=True)
    for action in ("bind-credential", "enqueue", "execute", "status", "reconcile", "seal-desk"):
        p = actions.add_parser(action, allow_abbrev=False)
        p.add_argument("--project", required=True)
        if action not in {"status", "seal-desk"}:
            p.add_argument("--provider", choices=tuple(_NAMES), required=True)
            p.add_argument("--account-file", type=Path, required=True)
        if action == "bind-credential":
            continue
        p.add_argument("--state-dir", type=Path, required=True)
        p.add_argument("--run", required=True)
        if action == "seal-desk":
            p.add_argument("--output", type=Path, required=True)
            continue
        if action == "status":
            continue
        p.add_argument("--checkout", type=Path, required=True)
        p.add_argument("--registry", type=Path, required=True)
        p.add_argument("--plugin-revision", type=int, required=True)
        p.add_argument("--model", required=True)
        p.add_argument("--commit", required=True)
        p.add_argument("--file", required=True)
        p.add_argument("--sha256", required=True)
        if action == "execute":
            p.add_argument("--archive", type=Path)
            p.add_argument("--binary", type=Path)
            for name in ("allow-provider", "share-file", "accept-cost"):
                p.add_argument("--" + name, action="store_true")


def run(args):
    try:
        out = _dispatch(args)
        print(json.dumps(out, sort_keys=True))
        return 3 if out.get("attempt_state") in {"dispatching", "unknown", "reconciling"} else 0
    except tasks.OwnerError as exc:
        print(f"mandor: {exc}", file=sys.stderr)
    except (ValueError, RuntimeError, OSError, KeyError, ImportError, TypeError):
        print(
            "mandor: sandbox binding or local state is unavailable; no authority granted",
            file=sys.stderr,
        )
    except Exception:  # noqa: BLE001 - never echo native or database diagnostics.
        print("mandor: inspect local task status before any further action", file=sys.stderr)
    return 1
