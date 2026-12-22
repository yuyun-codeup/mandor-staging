"""A strict projection of the stablyai/orca v1.4.318 local CLI contract."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

VERSION = "1.4.318"
MAX_ROWS = 64
MAX_BYTES = 256 * 1024
MAX_AGE_SECONDS = 15 * 60
CAPABILITY = "runtime-source-fence.v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_HEAD = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?\Z")
_STATUSES = {"todo", "in-progress", "in-review", "completed"}


class OrcaError(ValueError):
    """Only fixed, non-sensitive reason codes are exposed to the operator."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise OrcaError("malformed")
        obj[key] = value
    return obj


def _invalid_constant(_value: str) -> None:
    raise OrcaError("malformed")


def doc(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        raise OrcaError("output_limit")
    try:
        return mapping(
            json.loads(
                data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant
            )
        )
    except (UnicodeError, RecursionError, ValueError):
        raise OrcaError("malformed") from None


def mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OrcaError("malformed")
    return value


def _scope_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _ID.fullmatch(value)
        or value.lower().startswith(
            ("ghp_", "ghs_", "github_pat_", "xoxb-", "xoxp-", "sk-", "akia", "asia")
        )
    ):
        raise OrcaError("invalid_binding")
    return value


def _path(value: Any) -> PurePosixPath:
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.startswith("//")
        or len(value) > 4096
        or any(ord(ch) < 32 or ord(ch) == 127 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)
    ):
        raise OrcaError("path_scope_mismatch")
    p = PurePosixPath(value)
    if str(p) != value or ".." in p.parts or p == PurePosixPath("/"):
        raise OrcaError("path_scope_mismatch")
    return p


def _head(value: Any) -> str:
    if not isinstance(value, str) or not _HEAD.fullmatch(value) or not value.strip("0"):
        raise OrcaError("invalid_pin")
    return value


@dataclass(frozen=True)
class Scope:
    project: str
    repo_id: str
    repo_root: str
    worktree_root: str
    runtime_id: str
    primary_head: str

    def __post_init__(self) -> None:
        for item in (self.project, self.repo_id, self.runtime_id):
            _scope_id(item)
        if "::" in self.repo_id:
            raise OrcaError("invalid_binding")
        _path(self.repo_root)
        _path(self.worktree_root)
        _head(self.primary_head)


def _ref(scope: Scope, value: str) -> str:
    # Never return filesystem-based Orca worktree IDs, names, or free-form metadata.
    parts = (scope.project, scope.repo_id, value)
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _result(envelope: Any, scope: Scope, *, offline_status: bool = False) -> dict[str, Any]:
    e = mapping(envelope)
    if e.get("ok") is False:
        raise OrcaError("runtime_unavailable")
    if e.get("ok") is not True or not isinstance(e.get("id"), str) or not e["id"]:
        raise OrcaError("malformed")
    meta = mapping(e.get("_meta"))
    if meta.get("runtimeId") != scope.runtime_id and not (
        offline_status and meta.get("runtimeId") == "none"
    ):
        raise OrcaError("stale_runtime")
    return mapping(e.get("result"))


def check_status(envelope: Any, scope: Scope) -> None:
    result = _result(envelope, scope, offline_status=True)
    if mapping(result.get("target")) != {"kind": "local"}:
        raise OrcaError("remote_denied")
    app, runtime = mapping(result.get("app")), mapping(result.get("runtime"))
    if app.get("running") is not True or runtime.get("reachable") is not True:
        raise OrcaError("runtime_unavailable")
    if (
        runtime.get("state") != "ready"
        or runtime.get("connectionState") != "connected"
        or mapping(result.get("graph")).get("state") != "ready"
        or app.get("desktopWindowStatus") != "available"
    ):
        raise OrcaError("runtime_not_ready")
    if (
        runtime.get("runtimeId") != scope.runtime_id
        or envelope["_meta"]["runtimeId"] != scope.runtime_id
    ):
        raise OrcaError("stale_runtime")
    if runtime.get("appVersion") != VERSION:
        raise OrcaError("unsupported_version")
    caps = runtime.get("capabilities")
    if (
        not isinstance(caps, list)
        or not all(isinstance(c, str) for c in caps)
        or CAPABILITY not in caps
    ):
        raise OrcaError("capability_missing")


def check_repo(envelope: Any, scope: Scope) -> None:
    repo = mapping(_result(envelope, scope).get("repo"))
    if (
        repo.get("id") != scope.repo_id
        or repo.get("path") != scope.repo_root
        or repo.get("kind", "git") != "git"
        or repo.get("hiddenAt") is not None
    ):
        raise OrcaError("repo_scope_mismatch")
    if repo.get("connectionId") is not None or repo.get("executionHostId") not in (None, "local"):
        raise OrcaError("remote_denied")


def project_snapshot(payload: Any, scope: Scope, *, now: int) -> dict[str, Any]:
    """Project an untrusted recorded export, never operational or live evidence."""
    packet = mapping(payload)
    if type(packet.get("schema")) is not int or packet["schema"] != 1:
        raise OrcaError("unsupported_schema")
    if packet.get("project_id") != scope.project:
        raise OrcaError("project_scope_mismatch")
    captured = packet.get("captured_at")
    if type(captured) is not int or not 0 <= now - captured <= MAX_AGE_SECONDS:
        raise OrcaError("stale_snapshot")
    check_status(packet.get("status"), scope)
    check_repo(packet.get("repo"), scope)
    listing = _result(packet.get("listing"), scope)
    hs = mapping(listing.get("hostScope"))
    if hs.get("hostIds") != ["local"] or hs.get("omittedHostIds") != []:
        raise OrcaError("unverified_host_scope")
    rows, count = listing.get("worktrees"), listing.get("totalCount")
    if (
        not isinstance(rows, list)
        or type(count) is not int
        or count != len(rows)
        or count > MAX_ROWS
        or listing.get("truncated") is not False
    ):
        raise OrcaError("incomplete_listing")
    projected: dict[str, dict[str, Any]] = {}
    primary = 0
    locators: set[str] = set()
    for item in rows:
        row = mapping(item)
        if row.get("repoId") != scope.repo_id:
            raise OrcaError("repo_scope_mismatch")
        if row.get("hostId") != "local" or row.get("runtimeOwnerEnvironmentId") is not None:
            raise OrcaError("remote_denied")
        if row.get("isArchived") is not False:
            raise OrcaError("hidden_or_unknown")
        git = mapping(row.get("git"))
        if git.get("isBare") is not False or type(git.get("isMainWorktree")) is not bool:
            raise OrcaError("malformed")
        if (
            any(
                git.get(key, False) is not False
                for key in ("prunable", "removing", "removalRecorded")
            )
            or git.get("removalError") is not None
        ):
            raise OrcaError("stale_worktree")
        path = _path(git.get("path"))
        if row.get("id") != f"{scope.repo_id}::{path}":
            raise OrcaError("path_scope_mismatch")
        is_main = git["isMainWorktree"]
        sha = _head(git.get("head"))
        if is_main:
            primary += 1
            if str(path) != scope.repo_root or sha != scope.primary_head:
                raise OrcaError("reviewed_head_drift")
        elif (
            path == PurePosixPath(scope.repo_root)
            or path == PurePosixPath(scope.worktree_root)
            or not path.is_relative_to(scope.worktree_root)
        ):
            raise OrcaError("path_scope_mismatch")
        if row["id"] in locators:
            raise OrcaError("duplicate_worktree")
        locators.add(row["id"])
        identity_kind = "location"
        ref = _ref(scope, "path:" + row["id"])
        if "identity" in row:
            identity = mapping(row["identity"])
            instance = identity.get("instanceId")
            if identity.get("executionHostId") != "local":
                raise OrcaError("remote_denied")
            if (
                not isinstance(instance, str)
                or re.fullmatch(r"[A-Za-z0-9._~-]{1,128}", instance) is None
                or identity.get("key") != "wt2:local:" + instance
                or row.get("instanceId", instance) != instance
            ):
                raise OrcaError("identity_mismatch")
            identity_kind = "instance"
            ref = _ref(scope, "instance:" + instance)
        if ref in projected:
            raise OrcaError("duplicate_worktree")
        status = row.get("workspaceStatus")
        if status is not None and not isinstance(status, str):
            raise OrcaError("malformed")
        projected[ref] = {
            "ref": ref,
            "identity_kind": identity_kind,
            "head": sha,
            "primary": is_main,
            "status": status if status in _STATUSES else "unknown",
        }
    if primary != 1:
        raise OrcaError("missing_primary")
    return {
        "schema": 1,
        "source": "recorded",
        "observed_at": captured,
        "app_version": VERSION,
        "repo_ref": _ref(scope, scope.repo_id),
        "worktrees": [projected[k] for k in sorted(projected)],
        "publish_authorized": False,
    }
