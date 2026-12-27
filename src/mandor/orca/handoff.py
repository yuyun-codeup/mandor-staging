"""Read a private provider receipt as operator evidence, never as execution authority."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .contract import OrcaError, Scope, doc
from .local import owned_path


@dataclass(frozen=True)
class Selection:
    provider: str
    run_key: str
    file: str
    source_sha256: str
    receipt: Path
    artifact: Path


def _capture(path: Path, limit: int, scope: Scope) -> bytes:
    if any(path.is_relative_to(root) for root in (scope.repo_root, scope.worktree_root)):
        raise OrcaError("evidence_outside_workspace_required")
    owned_path(path, directory=False, private=True)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as src:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_uid != os.geteuid() or before.st_mode & 0o077
            or not 0 < before.st_size <= limit
        ):
            raise OrcaError("unsafe_evidence_file")
        raw = src.read(limit + 1)
        after = os.fstat(fd)
    if len(raw) != before.st_size or (
        before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns
    ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise OrcaError("unstable_evidence")
    return raw


_COMMON = {
    "schema", "source", "provider", "adapter", "model", "project_id", "run_key", "commit_sha",
    "input_sha256", "state", "artifact_sha256", "publish_authorized", "release_authorized",
}
_PROFILES = {
    "codex": (("owner_codex_cli", "openai", "codex_cli", "review_pending"),
              {"cli_version", "model_binding", "replayed"}),
    "claude": (("operator_invoked", "anthropic", "claude-code", "succeeded"),
               {"cli_version", "reason", "review_pending", "source_name_sha256"}),
    "grok": (("owner_grok_xai_responses", "grok", "xai_responses", "review_pending"),
             {"attempt"}),
}


def check_receipt(scope: Scope, selected: Selection) -> str:
    if selected.provider not in _PROFILES or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", selected.run_key
    ) or not re.fullmatch(r"[a-f0-9]{64}", selected.source_sha256):
        raise OrcaError("invalid_handoff_selection")
    if selected.receipt == selected.artifact:
        raise OrcaError("evidence_collision")
    evidence = doc(_capture(selected.receipt, 8192, scope))
    profile, extra = _PROFILES[selected.provider]
    if set(evidence) != _COMMON | extra or (
        type(evidence["schema"]) is not int or evidence["schema"] != 1
        or evidence["publish_authorized"] is not False or evidence["release_authorized"] is not False
        or tuple(evidence[k] for k in ("source", "provider", "adapter", "state")) != profile
        or evidence["commit_sha"] != scope.primary_head or evidence["project_id"] != scope.project
        or evidence["run_key"] != selected.run_key or evidence["input_sha256"] != selected.source_sha256
    ):
        raise OrcaError("provider_receipt_mismatch")
    model = evidence["model"]
    if not isinstance(model, str) or len(model) > 120:
        raise OrcaError("invalid_provider_receipt")
    if selected.provider == "claude":
        if not (
            evidence["cli_version"] == "2.1.358" and model == "haiku"
            and evidence["reason"] == "proposal_saved" and evidence["review_pending"] is True
            and evidence["source_name_sha256"] == hashlib.sha256(selected.file.encode()).hexdigest()
        ):
            raise OrcaError("invalid_provider_receipt")
    elif selected.provider == "codex":
        if not (
            evidence["cli_version"] == "0.180.0"
            and evidence["model_binding"] == "requested_or_dated_provider_model"
            and type(evidence["replayed"]) is bool
            and re.fullmatch(r"(?:gpt-|o[1-9](?:-|$))[A-Za-z0-9.-]{0,60}", model)
        ):
            raise OrcaError("invalid_provider_receipt")
    elif not (
        type(evidence["attempt"]) is int and evidence["attempt"] > 0
        and re.fullmatch(r"grok-[a-zA-Z0-9.-]{1,100}", model)
    ):
        raise OrcaError("invalid_provider_receipt")
    raw = _capture(selected.artifact, 16384, scope)
    digest = hashlib.sha256(raw).hexdigest()
    if evidence["artifact_sha256"] != digest:
        raise OrcaError("provider_artifact_mismatch")
    return digest


def check_git(scope: Scope, selected: Selection) -> None:
    from mandor.codex_source import ReviewError, git_blob

    try:
        repo = owned_path(Path(scope.repo_root), directory=True)
        git_blob(repo, scope.primary_head, selected.file, selected.source_sha256)
    except (ReviewError, OSError, ValueError):
        raise OrcaError("reviewed_git_binding_mismatch") from None
