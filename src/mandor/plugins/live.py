"""Closed registry dispatch to owner-consented native adapters. No manifest-driven imports."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .models import PluginError, PluginPrincipal
from .provenance import receipt_scope_sha256
from .registry import PluginRegistry


@dataclass(frozen=True, slots=True)
class InvocationResult:
    admission: dict
    receipt: dict
    exit_code: int

    def __post_init__(self):
        if self.receipt.get("state") in {"succeeded", "review_pending", "pending", "running", "failed"}:
            expected = receipt_scope_sha256(self.admission["plugin_id"], self.receipt)
            if self.admission.get("receipt_scope_sha256") != expected:
                raise PluginError("receipt_scope_mismatch")


def add_parser(actions):
    parser = actions.add_parser("invoke", allow_abbrev=False, help="use a pinned live plugin")
    choices = parser.add_subparsers(dest="plugin_id", required=True)
    for plugin in ("github-actions", "codex-cli", "claude-code", "grok"):
        p = choices.add_parser(plugin, allow_abbrev=False)
        p.add_argument("--run", required=True)
        p.add_argument("--revision", type=int, required=True)
        if plugin == "github-actions":
            p.add_argument("--config", type=Path, required=True)
            p.add_argument("--evidence", type=Path, required=True)
            p.add_argument("--run-id", type=int, required=True)
            p.add_argument("--attempt", type=int, required=True)
            p.add_argument("--allow-network", action="store_true")
        elif plugin == "codex-cli":
            for key in ("checkout", "archive", "state-dir"):
                p.add_argument("--" + key, type=Path, required=True)
            for key in ("commit", "file", "sha256", "model"):
                p.add_argument("--" + key, required=True)
            for key in ("allow-provider", "share-file", "accept-cost"):
                p.add_argument("--" + key, action="store_true")

        elif plugin == "claude-code":
            for key in ("repo", "binary", "state-dir"):
                p.add_argument("--" + key, type=Path, required=True)
            for key in ("head", "file", "source-sha256"):
                p.add_argument("--" + key, required=True)
            for key in ("allow-provider", "share-file", "accept-estimated-cost"):
                p.add_argument("--" + key, action="store_true")
        else:
            for key in ("repo", "state-dir"):
                p.add_argument("--" + key, type=Path, required=True)
            for key in ("commit", "source", "sha256", "model", "confirm-sha256"):
                p.add_argument("--" + key, required=True)
            p.add_argument("--attempt", type=int, default=1)
            p.add_argument("--allow-paid-source-upload", action="store_true")


def _hash(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def invoke_pinned(registry: PluginRegistry, who: PluginPrincipal, project_id: str,
                  run_id: str, plugin_id: str, *, expected_revision: int,
                  args: argparse.Namespace) -> InvocationResult:
    """Reject denied bindings before reading inputs. Check again atomically at admission."""
    registry.live_pin(who, project_id, run_id, plugin_id, expected_revision)
    if plugin_id == "github-actions":
        if args.allow_network is not True:
            raise PluginError("network_consent_required")
        from mandor.sandbox_cli import execute_observation, preflight_observation
        from mandor.sandbox_config import read_json, validate_config

        cfg = validate_config(read_json(args.config))
        if cfg["project_id"] != project_id:
            raise PluginError("foreign_project")
        preflight_observation(cfg, args)
        pin = _hash({"binding": cfg, "run_id": args.run_id, "attempt": args.attempt})
        scope = receipt_scope_sha256(plugin_id, {**cfg, "source": "github-actions",
                                               "run_id": args.run_id, "run_attempt": args.attempt})
        admission = registry.admit_live(who, project_id, run_id, plugin_id, expected_revision, pin,
                                        scope_sha256=scope)
        receipt = execute_observation(cfg, args)
        return InvocationResult(admission, receipt, {"succeeded": 0, "failed": 1}.get(receipt["state"], 3))
    if plugin_id in ("claude-code", "grok"):
        from .provider_review import invoke

        return invoke(registry, who, project_id, run_id, plugin_id, expected_revision, args)
    if plugin_id != "codex-cli":
        raise PluginError("capability_denied")
    if not all(x is True for x in (args.share_file, args.allow_provider, args.accept_cost)):
        raise PluginError("source_provider_cost_consents_required")
    from mandor.codex_cli import execute_review, load_receipt, prepare_review

    # The registry is the authority for these two identities. Input cannot override either.
    native = argparse.Namespace(**{**vars(args), "project": project_id, "run_key": run_id})
    blob, plan = prepare_review(native)
    pin = _hash({"plan": plan, "state_dir": str(native.state_dir.resolve())})
    scope = receipt_scope_sha256(plugin_id, {**plan, "source": "owner_codex_cli", "provider": "openai",
                                            "adapter": "codex_cli"})
    admission = registry.admit_live(who, project_id, run_id, plugin_id, expected_revision, pin,
                                    scope_sha256=scope)
    if admission["reused"]:
        # A crashed admission may have reached a billable provider. Never redispatch it.
        native.output = None
        receipt = load_receipt(native)
        if (receipt["commit_sha"], receipt["input_sha256"], receipt["model"]) != (
            native.commit, native.sha256, native.model
        ):
            raise PluginError("receipt_mismatch")
    else:
        receipt = execute_review(native, blob)
    return InvocationResult(admission, receipt, int(receipt["state"] != "review_pending"))
