"""Reproducible join of a stored admission and the safe identity on a native receipt."""

from __future__ import annotations

import hashlib
import json
import re

from .models import PluginError, scope_id


def receipt_scope_sha256(plugin: str, record: dict) -> str:
    if type(record) is not dict:
        raise PluginError("invalid_receipt_scope")
    names = {
        "github-actions": ("project_id", "source", "repository_id", "workflow_id", "head_sha",
                           "run_id", "run_attempt"),
        "codex-cli": ("project_id", "run_key", "source", "provider", "adapter", "cli_version",
                      "model", "commit_sha", "input_sha256"),
        "claude-code": ("project_id", "run_key", "source", "provider", "adapter", "cli_version",
                        "model", "commit_sha", "input_sha256", "source_name_sha256"),
        "grok": ("project_id", "run_key", "source", "provider", "adapter", "model", "commit_sha",
                 "input_sha256", "attempt"),
    }.get(plugin)
    if names is None:
        raise PluginError("invalid_receipt_scope")
    fields = {}
    for name in names:
        val = record.get(name)
        if name in {"repository_id", "workflow_id", "run_id", "run_attempt", "attempt"}:
            if type(val) is not int or not 0 < val <= 2**53 - 1:
                raise PluginError("invalid_receipt_scope")
        elif type(val) is not str or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}", val):
            raise PluginError("invalid_receipt_scope")
        if name in {"project_id", "run_key"}:
            scope_id(val)
        if name in {"commit_sha", "head_sha"} and not re.fullmatch("[a-f0-9]{40}", val):
            raise PluginError("invalid_receipt_scope")
        if name in {"input_sha256", "source_name_sha256"} and not re.fullmatch("[a-f0-9]{64}", val):
            raise PluginError("invalid_receipt_scope")
        fields[name] = val
    payload = {"schema": "mandor_plugin_receipt_scope_v1", "plugin_id": plugin, "fields": fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
