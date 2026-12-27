"""Additional reviewed coding adapters; durable registry admission precedes any agent start."""

from __future__ import annotations

import argparse

from .live import InvocationResult, _hash
from .models import PluginError
from .provenance import receipt_scope_sha256


def invoke(registry, who, project, run, plugin, revision, args):
    native = argparse.Namespace(**{**vars(args), "project": project, "run_key": run})
    if plugin == "claude-code":
        from mandor import claude_cli

        if not all(x is True for x in (args.allow_provider, args.share_file, args.accept_estimated_cost)):
            raise PluginError("source_provider_cost_consents_required")
        # Validate approved source and target, without starting an executable. The native
        # execution path independently verifies the binary and the same reviewed git bytes.
        target = claude_cli._target(native)
        claude_cli._source(native)
        digest = _hash({"binding": target, "state_dir": str(args.state_dir.resolve())})
        admitted = registry.admit_live(who, project, run, plugin, revision, digest,
                                       scope_sha256=receipt_scope_sha256(plugin, target))
        native.claude_action = "status" if admitted["reused"] else "run"
        report, code = claude_cli._execute(native)
    elif plugin == "grok":
        from mandor import grok_review

        if (args.allow_paid_source_upload is not True or args.confirm_sha256 != args.sha256
            or type(args.attempt) is not int):
            raise PluginError("explicit_paid_source_digest_required")
        native.revision = args.commit
        preview = argparse.Namespace(**{**vars(native), "operation": "plan", "state_dir": None,
                                        "allow_paid_source_upload": False, "confirm_sha256": None})
        target, rc = grok_review.execute(preview)
        if rc or target.get("state") != "offline_plan":
            raise PluginError("invalid_native_source_binding")
        digest = _hash({"binding": target, "filename": args.source, "state_dir": str(args.state_dir.resolve())})
        admitted = registry.admit_live(who, project, run, plugin, revision, digest,
                                       scope_sha256=receipt_scope_sha256(plugin, target))
        if admitted["reused"]:
            report, code = grok_review.inspect_saved(native)
        else:
            native.operation = "run"
            report, code = grok_review.execute(native)
    else:
        raise PluginError("capability_denied")
    return InvocationResult(admitted, report, code)
