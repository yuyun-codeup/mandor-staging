"""Bounded local configuration and observations for the operator-owned sandbox."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

CONFIG = "mandor.sandbox.config.v1"
OBSERVATION = "mandor.sandbox.observation.v1"
WORKFLOW = ".github/workflows/mandor-sandbox-acceptance.yml"
MAX_BYTES = 8192
CONFIG_KEYS = frozenset({"schema", "project_id", "owner", "repo", "repository_id", "head_sha",
                         "branch", "workflow_id"})
OBS_KEYS = CONFIG_KEYS | {"source", "run_id", "run_attempt", "workflow_path", "state", "reason",
                          "publish_authorized", "release_authorized"}
STATE_REASONS = {
    "pending": "awaiting_runner",
    "running": "runner_active",
    "succeeded": "acceptance_job_passed",
    "failed": "run_not_successful",
    "unknown": "unrecognized_run_state",
}


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def read_json(path: Path) -> object:
    """Read only a small regular file; never block on a named pipe."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        meta = os.fstat(src.fileno())
        if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= MAX_BYTES:
            raise ValueError("invalid input file")
        raw = src.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("invalid input size")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except RecursionError:
        raise ValueError("invalid input depth") from None


def write_new_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically publish a mode-0600 file without replacing any destination."""
    data = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    if len(data) > MAX_BYTES:
        raise ValueError("output too large")
    fd, temp = tempfile.mkstemp(prefix=".mandor-sandbox-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.link(temp, path)
    finally:
        os.unlink(temp)


def _id(value: object) -> bool:
    return type(value) is int and 0 < value <= 2**53 - 1


def _name(value: object, pattern: str) -> bool:
    return type(value) is str and re.fullmatch(pattern, value, re.ASCII) is not None


def validate_config(value: object) -> dict[str, Any]:
    """Accept an exact, secret-free binding; users supply IDs rather than URLs."""
    if type(value) is not dict or value.keys() != CONFIG_KEYS or value["schema"] != CONFIG:
        raise ValueError("invalid configuration shape")
    if not (
        _name(value["project_id"], r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
        and _name(value["owner"], r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
        and _name(value["repo"], r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
        and _id(value["repository_id"]) and _id(value["workflow_id"])
        and _name(value["head_sha"], r"[0-9a-f]{40}") and value["head_sha"] != "0" * 40
        and _name(value["branch"], r"[A-Za-z0-9][A-Za-z0-9_./-]{0,119}")
        and ".." not in value["branch"]
        and all(part and not part.startswith(".") and not part.endswith((".", ".lock"))
                for part in value["branch"].split("/"))
    ):
        raise ValueError("invalid project or repository binding")
    for field in ("project_id", "owner", "repo", "branch"):
        if re.search(r"(?:gh[pousr]_|github_pat_|sk-[A-Za-z0-9]{16})", value[field], re.IGNORECASE):
            raise ValueError("invalid identifier")
    return dict(value)


def validate_observation(value: object) -> dict[str, Any]:
    """Validate untrusted on-disk display data. Never authenticate a result with this."""
    if type(value) is not dict or value.keys() != OBS_KEYS or value["schema"] != OBSERVATION:
        raise ValueError("invalid observation shape")
    validate_config({**{key: value[key] for key in CONFIG_KEYS}, "schema": CONFIG})
    state = value["state"]
    if not (
        value["source"] == "github-actions" and value["workflow_path"] == WORKFLOW
        and _id(value["run_id"]) and _id(value["run_attempt"])
        and type(state) is str and state in STATE_REASONS and value["reason"] == STATE_REASONS[state]
        and value["publish_authorized"] is False and value["release_authorized"] is False
    ):
        raise ValueError("invalid observation")
    return dict(value)
