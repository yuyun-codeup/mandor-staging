"""Explicit optional adapters; observed evidence is not approval or release."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor.sandbox_config import read_json, validate_observation
from mandor.sandbox_review import digest

from .session import HOLD, candidate, need, private_bytes, private_dir, result, run_key
from .steps import _latest, invoke


def specify(args, pins):
    from mandor.plugins.cli import local_principal
    from mandor.plugins.registry import PluginRegistry
    from mandor.specify.owner import checkpoints
    from mandor.specify.runtime import SpecifyWorkflows

    root = args.session
    r, data = result(root, pins)
    need(args.confirm_artifact == r["artifact_sha256"], "review_artifact_first")
    workflow = private_bytes(args.workflow, limit=32768)
    need(hashlib.sha256(workflow).hexdigest() == args.workflow_sha256, "workflow_digest_mismatch")
    private_dir(args.ledger)
    project = pins["target"]["project_id"]
    key = run_key(pins)
    access, operator = local_principal(project)
    with (
        PluginRegistry(args.registry, access=access, read_only=True) as plugins,
        SpecifyWorkflows(":memory:", registry=plugins, access=access, read_only=True) as engine,
    ):

        def revision():
            return plugins.require(operator, project, "specify", "preview").revision

        rev = revision()
        flow = engine.inspect(operator, project, lambda: workflow)
        record = checkpoints(
            flow,
            project=project,
            run=key,
            revision=rev,
            current_revision=revision,
            ledger=args.ledger,
            step=args.phase,
            artifact=root / "result.txt",
        )
    need(
        record["source"] == "operator_local_artifact"
        and record["project_id"] == project
        and record["run_id"] == key
        and record["plugin_revision"] == rev
        and record["steps_executed"] == 0
        and record["gates_approved"] == 0
        and record["publish_authorized"] is False
        and any(
            v == {"step": args.phase, "sha256": r["artifact_sha256"], "bytes": len(data)}
            for v in record["recorded"]
        ),
        "specify_checkpoint_not_verified",
    )
    out = {
        "state": "local_phase_artifact_recorded",
        "selection_sha256": digest(pins),
        "artifact_sha256": r["artifact_sha256"],
        "workflow_sha256": args.workflow_sha256,
        "workflow_fingerprint": record["fingerprint"],
        "plugin_revision": rev,
        "phase": args.phase,
        "steps_executed": 0,
        "gates_approved": 0,
        **HOLD,
    }
    _latest(root / "specify.json", out)
    return out


def webhook(args, pins):
    from mandor.sandbox_webhook import binding

    need(args.allow_github_read, "github_read_opt_in_required")
    root = args.session
    target, c = candidate(root, pins)
    private_dir(args.store_dir)
    with TemporaryDirectory(dir=root) as d:
        out = Path(d) / "checked.json"
        invoke(
            [
                "sandbox",
                "webhook-reconcile",
                "--config",
                root / "candidate-target.json",
                "--run-id",
                c["run_id"],
                "--attempt",
                c["attempt"],
                "--store-dir",
                args.store_dir,
                "--evidence",
                out,
                "--allow-network",
            ],
            allowed=(0, 1, 3),
        )
        full = read_json(out)
    obs = validate_observation(full["observation"])
    received = full["receipt"]
    need(
        full["schema"] == "mandor.sandbox.webhook-reconcile.v1"
        and full["result_source"] == "independent_github_get"
        and full["release_authorized"] is False
        and full["publish_authorized"] is False
        and received["wake_up_only"] is True
        and received["provider_state_verified"] is False
        and received["publish_authorized"] is False
        and received["scope_sha256"] == binding(target, c["run_id"], c["attempt"])
        and received["mode"] in ("loopback_received", "operator_capture")
        and obs["run_id"] == c["run_id"]
        and obs["run_attempt"] == c["attempt"]
        and all(obs[k] == v for k, v in target.items() if k != "schema"),
        "webhook_scope_mismatch",
    )
    summary = {
        "source": "private_receipt_and_independent_get",
        "candidate_sha256": digest(c),
        "provenance": received["mode"],
        "observed_state": obs["state"],
        "wake_up_only": True,
        "internet_origin_verified": False,
        "selection_sha256": digest(pins),
        **HOLD,
    }
    _latest(root / "webhook.json", summary)
    return summary


def orca(args, pins):
    need(args.allow_local_read, "explicit_desktop_read_required")
    root = args.session
    checked, _ = result(root, pins)
    report = invoke(
        [
            "orca",
            "agent-handoff",
            "--allow-local-read",
            "--provider",
            pins["provider"],
            "--run-key",
            run_key(pins),
            "--file",
            pins["file"],
            "--source-sha256",
            pins["input_sha256"],
            "--receipt",
            root / "coding.json",
            "--artifact",
            root / "result.txt",
        ]
    )
    expected = {
        "source": "operator_orca_handoff",
        "commit_sha": pins["target"]["head_sha"],
        "git_binding": "local_git_at_reviewed_commit",
        "input_sha256": pins["input_sha256"],
        "provider_profile": pins["provider"],
        "artifact_sha256": checked["artifact_sha256"],
        "provider_evidence": "operator_imported_receipt_and_matching_artifact",
        "agent_invoked_by_orca": False,
        "new_provider_calls": 0,
        "independently_attested_provider_call": False,
        "decision": "HOLD",
        **HOLD,
    }
    need(
        all(type(report.get(k)) is type(v) and report[k] == v for k, v in expected.items())
        and report["desktop"]["source"] == "local_cli"
        and report["desktop"]["repo_scope"] == "matched",
        "actual_desktop_not_verified",
    )
    out = {
        **expected,
        "selection_sha256": digest(pins),
        "desktop_source": "local_cli",
        "desktop_version": report["desktop"]["app_version"],
    }
    _latest(root / "orca.json", out)
    return out


def registry(args, pins):
    """Read one admission. Never install/enable/dispatch or infer vendor completion from it."""
    root = args.session
    checked, _ = result(root, pins)
    from .canonical import PLUGINS

    plugin, capability = PLUGINS[pins["provider"]]
    p = pins["target"]["project_id"]
    record = invoke(
        [
            "plugins",
            "--db",
            args.registry,
            "--project",
            p,
            "admission",
            plugin,
            "--run",
            run_key(pins),
        ]
    )
    need(
        record.get("source") == "local_plugin_admission"
        and record.get("project_id") == p
        and record.get("plugin_id") == plugin
        and record.get("capability") == capability
        and record.get("run_key") == run_key(pins)
        and type(record.get("revision")) is int
        and record["revision"] > 0
        and record.get("publish_authorized") is False
        and record.get("release_authorized") is False,
        "foreign_plugin_admission",
    )
    if (root / "canonical.json").exists():
        task = read_json(root / "canonical.json")
        need(
            task["plugin_revision"] == record["revision"]
            and task["receipt_sha256"] == digest(read_json(root / "coding.json"))
            and task["run_id"] == run_key(pins),
            "admission_revision_differs_from_task",
        )
    binding = record.get("receipt_scope_sha256")
    state = "registry_admission_only_not_execution_evidence"
    if binding is not None:
        from mandor.plugins.provenance import receipt_scope_sha256

        need(
            binding == receipt_scope_sha256(plugin, read_json(root / "coding.json")),
            "native_receipt_and_admission_differ",
        )
        state = "registry_admission_bound_to_native_receipt"
    out = {
        "state": state,
        "selection_sha256": digest(pins),
        "plugin_id": plugin,
        "capability": capability,
        "receipt_scope_sha256": binding,
        "revision": record["revision"],
        "native_artifact_sha256": checked["artifact_sha256"],
        "receipt_sha256": digest(read_json(root / "coding.json")),
        "new_provider_calls": 0,
        **HOLD,
    }
    _latest(root / "plugin.json", out)
    return out
