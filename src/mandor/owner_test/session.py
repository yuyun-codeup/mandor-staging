"""Immutable on-disk pins and joins for an owner-controlled, private acceptance session."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from mandor.sandbox_config import read_json, validate_config, write_new_json
from mandor.sandbox_review import digest

HOLD = {"publish_authorized": False, "release_authorized": False}
PROVIDERS = {
    "codex": ("openai", "codex_cli", "owner_codex_cli"),
    "claude": ("anthropic", "claude-code", "operator_invoked"),
    "grok": ("grok", "xai_responses", "owner_grok_xai_responses"),
}


class JourneyDenied(ValueError):
    """Bounded internal reason, never provider text."""


def need(condition, reason):
    if not condition:
        raise JourneyDenied(reason)


def ident(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def sha(value, length=64):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def private_dir(path, *, create=False):
    if create:
        need(path.is_absolute() and path.parent.resolve() == path.parent, "invalid_session")
        path.mkdir(mode=0o700)
    need(path.is_absolute() and path.resolve() == path and path != Path("/"), "invalid_session")
    info = path.lstat()
    need(
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
        "private_directory_required",
    )
    return path


def private_bytes(path, limit=16384):
    need(path.is_absolute() and path.parent.resolve() == path.parent, "invalid_private_input")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        need(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077
            and 0 < info.st_size <= limit,
            "invalid_private_input",
        )
        data = f.read(limit + 1)
        need(len(data) == info.st_size, "invalid_private_input")
        return data


def put_bytes(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_EXCL | os.O_CREAT, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def initialize(args):
    from mandor.codex_source import git_blob

    target = validate_config(read_json(args.target))
    need(
        ident(args.issue)
        and ident(args.source_run_id)
        and ident(args.source_attempt)
        and args.provider in PROVIDERS
        and isinstance(args.model, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}", args.model),
        "invalid_selection",
    )
    need(args.provider != "claude" or args.model == "haiku", "unsupported_claude_model")
    repo = args.checkout.resolve(strict=True)
    need(not args.session.resolve().is_relative_to(repo), "private_session_outside_checkout")
    git_blob(repo, target["head_sha"], args.file, args.source_sha256)
    pins = {
        "schema": 1,
        "target": target,
        "checkout": str(repo),
        "file": args.file,
        "input_sha256": args.source_sha256,
        "issue": args.issue,
        "source_run_id": args.source_run_id,
        "source_attempt": args.source_attempt,
        "provider": args.provider,
        "execution_mode": args.execution_mode,
        "model": args.model,
    }
    session = private_dir(args.session, create=True)
    write_new_json(session / "selection.json", pins)
    write_new_json(session / "selection-seal.json", {"sha256": digest(pins)})
    write_new_json(session / "source-target.json", target)
    return {"state": "local_pins_created", "selection_sha256": digest(pins), **HOLD}


def selection(path):
    private_dir(path)
    pins = read_json(path / "selection.json")
    need(
        type(pins) is dict
        and set(pins)
        == {
            "schema",
            "target",
            "checkout",
            "file",
            "input_sha256",
            "issue",
            "source_run_id",
            "source_attempt",
            "provider",
            "execution_mode",
            "model",
        }
        and pins["schema"] == 1,
        "invalid_selection",
    )
    target = validate_config(pins["target"])
    need(
        validate_config(read_json(path / "source-target.json")) == target
        and read_json(path / "selection-seal.json") == {"sha256": digest(pins)}
        and pins["execution_mode"] in ("canonical", "direct")
        and pins["provider"] in PROVIDERS
        and sha(pins["input_sha256"])
        and all(ident(pins[k]) for k in ("issue", "source_run_id", "source_attempt"))
        and isinstance(pins["model"], str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}", pins["model"]),
        "invalid_selection",
    )
    return pins


def run_key(pins):
    # Include the source run and attempt even for provider receipts without discrete attempt fields.
    return "uat-" + digest({k: v for k, v in pins.items() if k != "checkout"})[:44]


def validated_coding(pins, receipt, data):
    provider, adapter, source = PROVIDERS[pins["provider"]]
    expected = {
        "provider": provider,
        "adapter": adapter,
        "source": source,
        "project_id": pins["target"]["project_id"],
        "run_key": run_key(pins),
        "commit_sha": pins["target"]["head_sha"],
        "model": pins["model"],
        "input_sha256": pins["input_sha256"],
        **HOLD,
    }
    need(
        type(receipt) is dict
        and all(type(receipt.get(k)) is type(v) and receipt[k] == v for k, v in expected.items()),
        "coding_receipt_scope_mismatch",
    )
    if pins["provider"] == "claude":
        need(
            receipt.get("state") == "succeeded" and receipt.get("review_pending") is True,
            "coding_review_unavailable",
        )
    else:
        need(receipt.get("state") == "review_pending", "coding_review_unavailable")
    if pins["provider"] == "grok":
        need(
            type(receipt.get("attempt")) is int
            and receipt["attempt"]
            == (1 if pins["execution_mode"] == "canonical" else pins["source_attempt"]),
            "coding_receipt_scope_mismatch",
        )
    need(
        0 < len(data) <= 16384
        and receipt.get("artifact_sha256") == hashlib.sha256(data).hexdigest(),
        "artifact_digest_mismatch",
    )
    return {**expected, "state": "review_pending", "artifact_sha256": receipt["artifact_sha256"]}


def result(session, pins):
    receipt = read_json(session / "coding.json")
    data = private_bytes(session / "result.txt")
    return validated_coding(pins, receipt, data), data


def candidate(path, pins):
    data = read_json(path / "candidate.json")
    target = validate_config(read_json(path / "candidate-target.json"))
    need(
        type(data) is dict
        and set(data)
        == {
            "schema",
            "target_sha256",
            "selection_sha256",
            "artifact_sha256",
            "run_id",
            "attempt",
            "reviewer_id",
            "base_sha",
            "base_branch",
            "path",
        }
        and data["schema"] == 1
        and data["target_sha256"] == digest(target)
        and data["selection_sha256"] == digest(pins)
        and sha(data["artifact_sha256"])
        and all(ident(data[k]) for k in ("run_id", "attempt", "reviewer_id"))
        and sha(data["base_sha"], 40)
        and data["path"] == "docs/mandor-pilot.md",
        "invalid_candidate",
    )
    source = pins["target"]
    need(
        all(
            target[k] == source[k]
            for k in ("project_id", "owner", "repo", "repository_id", "workflow_id")
        )
        and data["artifact_sha256"] == result(path, pins)[0]["artifact_sha256"],
        "foreign_candidate",
    )
    return target, data


def freeze(args, pins):
    proof, _ = result(args.session, pins)
    target = validate_config(read_json(args.target))
    need(
        args.confirm_artifact == proof["artifact_sha256"]
        and all(
            target[k] == pins["target"][k]
            for k in ("project_id", "owner", "repo", "repository_id", "workflow_id")
        )
        and all(ident(x) for x in (args.run_id, args.attempt, args.reviewer_id))
        and sha(args.base_sha, 40)
        and args.base_sha != target["head_sha"]
        and args.base_branch != target["branch"]
        and validate_config({**target, "branch": args.base_branch}),
        "invalid_candidate",
    )
    data = {
        "schema": 1,
        "target_sha256": digest(target),
        "selection_sha256": digest(pins),
        "artifact_sha256": proof["artifact_sha256"],
        "run_id": args.run_id,
        "attempt": args.attempt,
        "reviewer_id": args.reviewer_id,
        "base_sha": args.base_sha,
        "base_branch": args.base_branch,
        "path": "docs/mandor-pilot.md",
    }
    # Publish the COMPLETE commitment first. A crash before writing the derived
    # config can only be resumed with the very same base/run/artifact/reviewer.
    for name, item in (("candidate.json", data), ("candidate-target.json", target)):
        dst = args.session / name
        try:
            write_new_json(dst, item)
        except FileExistsError:
            need(read_json(dst) == item, "existing_candidate_differs")
    return {
        "state": "operator_selected_candidate",
        "selection_sha256": digest(pins),
        "candidate_sha256": digest(data),
        "artifact_sha256": proof["artifact_sha256"],
        **HOLD,
    }
