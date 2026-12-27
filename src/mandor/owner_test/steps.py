"""Invoke documented Mandor CLI boundaries; no new provider client and no automatic retries."""

from __future__ import annotations

import hashlib
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from mandor.sandbox_config import read_json, validate_observation, write_new_json
from mandor.sandbox_review import digest

from .session import (
    HOLD,
    candidate,
    need,
    private_bytes,
    private_dir,
    put_bytes,
    result,
    run_key,
    validated_coding,
)


def invoke(argv, allowed=(0,)):
    from mandor.cli import main

    output = io.StringIO()
    try:
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            code = main([str(x) for x in argv])
    except SystemExit:
        raise ValueError("component_unavailable") from None
    need(code in allowed, "component_failed_inspect_private_state")
    raw = output.getvalue()
    need(0 < len(raw) < 32768, "invalid_component_output")
    value = json.loads(raw)
    need(isinstance(value, dict), "invalid_component_output")
    return value


def coding(args, pins, recover=False):
    root = args.session
    if (root / "coding.json").exists():
        receipt, _ = result(root, pins)
        return {
            "state": "existing_review_verified",
            "artifact_sha256": receipt["artifact_sha256"],
            **HOLD,
        }
    key, p = run_key(pins), pins["target"]["project_id"]
    state = root / "provider"
    if not state.exists():
        private_dir(state, create=True)
    else:
        private_dir(state)
    selector = ["--project", p, "--run-key", key, "--state-dir", state]
    vendor = pins["provider"]
    if not recover:
        need(
            args.allow_provider
            and args.share_file
            and args.accept_cost
            and args.confirm_sha256 == pins["input_sha256"],
            "paid_data_consent_required",
        )
        if vendor != "grok":
            need(args.tool is not None and args.tool.is_absolute(), "explicit_native_tool_required")
        else:
            need(args.tool is None, "grok_uses_official_https_only")
        # Durable one-shot admission across launch interruption. Native adapters also
        # maintain their own idempotency records. Recovery is always read-only.
        intent = {
            "selection_sha256": digest(pins),
            "provider": vendor,
            "run_key": key,
            "may_have_been_sent": True,
        }
        pending = {
            "state": "unknown",
            "provider": vendor,
            "run_key": key,
            "next": "recover-code_before_any_new_paid_run",
            **HOLD,
        }
        try:
            write_new_json(root / "dispatch.json", intent)
        except FileExistsError:
            need(read_json(root / "dispatch.json") == intent, "direct_admission_changed")
            return pending
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        try:
            if vendor == "codex":
                invoke(
                    [
                        "codex",
                        "run",
                        *selector,
                        "--checkout",
                        pins["checkout"],
                        "--commit",
                        pins["target"]["head_sha"],
                        "--file",
                        pins["file"],
                        "--sha256",
                        pins["input_sha256"],
                        "--model",
                        pins["model"],
                        "--archive",
                        args.tool,
                        "--allow-provider",
                        "--share-file",
                        "--accept-cost",
                    ]
                )
            elif vendor == "claude":
                invoke(
                    [
                        "claude",
                        "run",
                        *selector,
                        "--repo",
                        pins["checkout"],
                        "--head",
                        pins["target"]["head_sha"],
                        "--file",
                        pins["file"],
                        "--source-sha256",
                        pins["input_sha256"],
                        "--binary",
                        args.tool,
                        "--allow-provider",
                        "--share-file",
                        "--accept-estimated-cost",
                    ]
                )
            else:
                invoke(
                    [
                        "grok-review",
                        "run",
                        *selector,
                        "--repo",
                        pins["checkout"],
                        "--revision",
                        pins["target"]["head_sha"],
                        "--source",
                        pins["file"],
                        "--sha256",
                        pins["input_sha256"],
                        "--model",
                        pins["model"],
                        "--attempt",
                        pins["source_attempt"],
                        "--allow-paid-source-upload",
                        "--confirm-sha256",
                        pins["input_sha256"],
                    ]
                )
        except (ValueError, OSError, TypeError, RuntimeError, ImportError):
            return pending
    if vendor == "codex":
        artifact = root / "provider-export.txt"
        receipt = invoke(
            ["codex", "receipt", *selector] + ([] if artifact.exists() else ["--output", artifact])
        )
    elif vendor == "claude":
        receipt = invoke(
            [
                "claude",
                "status",
                *selector,
                "--head",
                pins["target"]["head_sha"],
                "--file",
                pins["file"],
                "--source-sha256",
                pins["input_sha256"],
            ]
        )
        artifact = (
            state
            / ("claude-" + hashlib.sha256(json.dumps([p, key]).encode()).hexdigest())
            / "proposal.txt"
        )
    else:
        folder = state / hashlib.sha256(f"grok\0{p}\0{key}".encode()).hexdigest()
        from argparse import Namespace

        from mandor.grok_review import inspect_saved

        inspected, code = inspect_saved(
            Namespace(
                project=p,
                run_key=key,
                revision=pins["target"]["head_sha"],
                sha256=pins["input_sha256"],
                model=pins["model"],
                attempt=pins["source_attempt"],
                state_dir=state,
            )
        )
        need(
            code == 0 and inspected.pop("private_run_directory") == folder.name,
            "native_result_unknown",
        )
        receipt = inspected
        artifact = folder / "review.txt"
    data = private_bytes(artifact)
    evidence = validated_coding(pins, receipt, data)
    if (root / "result.txt").exists():
        need(private_bytes(root / "result.txt") == data, "prior_artifact_conflicts")
    else:
        put_bytes(root / "result.txt", data)
    write_new_json(root / "coding.json", receipt)
    return {
        "state": "review_pending",
        "provider": vendor,
        "artifact_sha256": evidence["artifact_sha256"],
        "inspected_by_human": False,
        **HOLD,
    }


def archive(args, pins):
    from mandor.object_storage import LocalObjectStorage

    receipt, data = result(args.session, pins)
    sha = receipt["artifact_sha256"]
    need(args.confirm_artifact == sha, "exact_artifact_confirmation_required")
    p = pins["target"]["project_id"]
    dest = args.session / "cas"
    if not dest.exists():
        private_dir(dest, create=True)
    private_dir(dest)
    store = LocalObjectStorage(dest)
    handle = store.put(p, data, expected_digest=sha)
    need(handle.digest == sha and store.get(p, sha) == data, "local_cas_verification_failed")
    record = {
        "source": "private_local_cas",
        "project_id": p,
        "selection_sha256": digest(pins),
        "artifact_sha256": sha,
        "size": len(data),
        **HOLD,
    }
    dest = args.session / "archive.json"
    if not dest.exists():
        write_new_json(dest, record)
    need(read_json(dest) == record, "local_cas_conflict")
    return {"state": "local_bytes_verified", "size": len(data), "artifact_sha256": sha, **HOLD}


def check_issue(root, pins, *, read_remote=False, first=False):
    from mandor.sandbox_github import SandboxGitHub, SandboxGitHubError

    target = pins["target"]
    where = root / "issue.json"
    if read_remote:
        try:
            api = SandboxGitHub(
                target["owner"], target["repo"], target["repository_id"], target["head_sha"]
            )
            api.verify_target()
            raw = api.get_issue(pins["issue"])
        except SandboxGitHubError:
            raise ValueError("issue_read_unavailable") from None
        expected = f"https://api.github.com/repos/{target['owner']}/{target['repo']}"
        need(
            type(raw) is dict
            and type(raw.get("number")) is int
            and raw["number"] == pins["issue"]
            and "pull_request" not in raw
            and raw.get("state") == "open"
            and type(raw.get("id")) is int
            and 0 < raw["id"] <= 2**53 - 1
            and isinstance(raw.get("repository_url"), str)
            and raw["repository_url"].isascii()
            and raw["repository_url"].lower() == expected.lower(),
            "wrong_or_closed_source_issue",
        )
        fresh = {
            "schema": 1,
            "selection_sha256": digest(pins),
            "issue_number": pins["issue"],
            "issue_id": raw["id"],
            "repository_id": target["repository_id"],
        }
        if first:
            try:
                write_new_json(where, fresh)
            except FileExistsError:
                pass
        need(read_json(where) == fresh, "issue_identity_changed")
    row = read_json(where)
    need(
        row.get("selection_sha256") == digest(pins)
        and row.get("issue_number") == pins["issue"]
        and row.get("repository_id") == target["repository_id"]
        and type(row.get("issue_id")) is int
        and row["issue_id"] > 0,
        "issue_not_bound",
    )
    return row["issue_id"]


def actions(args, pins, which):
    need(args.allow_github_read, "github_read_opt_in_required")
    root = args.session
    if which == "source":
        check_issue(root, pins, read_remote=True, first=True)
        target, number, attempt = pins["target"], pins["source_run_id"], pins["source_attempt"]
    else:
        target, c = candidate(root, pins)
        number, attempt = c["run_id"], c["attempt"]
    config = root / f"{which}-target.json"
    dest = root / f"{which}-actions.json"
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(dir=root) as folder:
        fresh = Path(folder) / "observation.json"
        invoke(
            [
                "sandbox",
                "observe",
                "--config",
                config,
                "--run-id",
                number,
                "--attempt",
                attempt,
                "--allow-network",
                "--evidence",
                fresh,
            ],
            allowed=(0, 1, 3),
        )
        row = validate_observation(read_json(fresh))
        need(
            all(row[k] == v for k, v in target.items() if k != "schema")
            and row["run_id"] == number
            and row["run_attempt"] == attempt,
            "actions_scope_mismatch",
        )
        os.replace(fresh, dest)
    return {
        "state": row["state"],
        "reason": row["reason"],
        "run_id": number,
        "attempt": attempt,
        **HOLD,
    }


def recent_review(root, pins):
    target, c = candidate(root, pins)
    pr = read_json(root / "draft-verify.json")["pr_number"]
    report = read_json(root / "review.json")
    row = report["observation"]
    observation = validate_observation(read_json(root / "candidate-actions.json"))
    exp = {
        "schema": "mandor.sandbox.review.v1",
        "project_id": target["project_id"],
        "repository_id": target["repository_id"],
        "head_sha": target["head_sha"],
        "workflow_id": target["workflow_id"],
        "run_id": c["run_id"],
        "run_attempt": c["attempt"],
        "observation_canonical_sha256": digest(observation),
        "issue_number": pins["issue"],
        "issue_id": check_issue(root, pins),
        "pr_number": pr,
        "reviewer_id": c["reviewer_id"],
        "run_state": observation["state"],
        **HOLD,
    }
    need(
        all(type(row.get(k)) is type(v) and row[k] == v for k, v in exp.items())
        and row.get("pr_author_id") != c["reviewer_id"]
        and report["artifact_sha256"] == digest(row),
        "review_scope_mismatch",
    )
    seq = report["sequence"]
    scope = digest(
        {
            "config": target,
            "selection": [c["run_id"], c["attempt"], pins["issue"], pr, c["reviewer_id"]],
        }
    )
    need(
        type(seq) is int and seq > 0 and report["event_id"] == f"review-event-{scope}-{seq}",
        "outbox_event_mismatch",
    )
    return report


def _latest(path, value):
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(dir=path.parent) as d:
        stage = Path(d) / "record.json"
        write_new_json(stage, value)
        os.replace(stage, path)


def candidate_action(args, pins):
    root = args.session
    target, c = candidate(root, pins)
    need(args.allow_github_read, "github_read_opt_in_required")
    cfg = [
        "--config",
        root / "candidate-target.json",
        "--observation",
        root / "candidate-actions.json",
        "--run-id",
        c["run_id"],
        "--attempt",
        c["attempt"],
    ]
    obs = validate_observation(read_json(root / "candidate-actions.json"))
    need(
        obs["state"] == "succeeded"
        and obs["run_id"] == c["run_id"]
        and obs["run_attempt"] == c["attempt"]
        and all(obs[k] == v for k, v in target.items() if k != "schema"),
        "successful_candidate_run_required",
    )
    if args.step == "draft-prepare":
        need(args.confirm_artifact == c["artifact_sha256"], "review_artifact_first")
        proof = invoke(
            [
                "sandbox",
                "draft-prepare",
                *cfg,
                "--artifact",
                root / "result.txt",
                "--base-branch",
                c["base_branch"],
                "--base-sha",
                c["base_sha"],
                "--path",
                c["path"],
                "--reviewed-sha256",
                c["artifact_sha256"],
                "--proposal",
                root / "proposal.json",
                "--confirm-reviewed",
                "--allow-network",
            ]
        )
        need(
            proof.get("status") == "prepared_only"
            and proof.get("draft_created") is False
            and proof.get("publish_authorized") is False
            and proof.get("release_authorized") is False,
            "proposal_not_verified",
        )
        write_new_json(root / "draft-prepare.json", proof)
        return proof
    prepared = read_json(root / "draft-prepare.json")
    if args.step == "draft-verify":
        need(
            type(args.pr) is int and 0 < args.pr <= 2**53 - 1 and args.pr != pins["issue"],
            "invalid_operator_pr",
        )
        if (root / "draft-verify.json").exists():
            need(
                read_json(root / "draft-verify.json")["pr_number"] == args.pr,
                "cannot_replace_pinned_pr",
            )
        proof = invoke(
            [
                "sandbox",
                "draft-verify",
                *cfg,
                "--artifact",
                root / "result.txt",
                "--proposal",
                root / "proposal.json",
                "--proposal-sha256",
                prepared["proposal_sha256"],
                "--pr",
                args.pr,
                "--allow-network",
            ]
        )
        need(
            proof.get("status") == "matching_draft_observed"
            and proof.get("pr_number") == args.pr
            and proof.get("proposal_sha256") == prepared["proposal_sha256"]
            and proof.get("draft_created_by_mandor") is False,
            "draft_scope_mismatch",
        )
        _latest(root / "draft-verify.json", proof)
        return proof
    draft = read_json(root / "draft-verify.json")
    need(
        draft["proposal_sha256"] == prepared["proposal_sha256"]
        and draft["pr_number"] != pins["issue"],
        "draft_scope_mismatch",
    )
    proof = invoke(
        [
            "sandbox",
            "review",
            *cfg,
            "--store-dir",
            root / "reviews",
            "--issue",
            pins["issue"],
            "--pr",
            draft["pr_number"],
            "--reviewer-id",
            c["reviewer_id"],
            "--allow-network",
        ]
    )
    need(
        proof["observation"]["pr_id"] == draft["pr_id"]
        and proof["observation"].get("issue_id") == check_issue(root, pins),
        "draft_or_issue_identity_changed",
    )
    _latest(root / "review.json", proof)
    record = recent_review(root, pins)
    return {
        "state": record["observation"]["decision"],
        "event_id": record["event_id"],
        "pr": draft["pr_number"],
        "artifact_sha256": c["artifact_sha256"],
        **HOLD,
    }


def notify(args, pins):
    root = args.session
    record = recent_review(root, pins)
    need(args.confirm_event == record["event_id"], "confirm_exact_event")
    common = [
        "--config",
        root / "candidate-target.json",
        "--store-dir",
        root / "reviews",
        "--maildir",
        root / "maildir",
    ]
    if not (root / "maildir").exists():
        invoke(["sandbox", "notify-init", *common, "--confirm-local-maildir"])
    proof = invoke(["sandbox", "notify", *common, "--event-id", record["event_id"]])
    need(
        proof.get("event_id") == record["event_id"]
        and proof.get("external_delivery") is False
        and proof.get("channel") == "local_maildir"
        and proof.get("delivery") in ("delivered", "already_delivered", "reconciled"),
        "delivery_not_confirmed",
    )
    _latest(root / "notification.json", {**proof, "review_sha256": record["artifact_sha256"]})
    return {"state": "local_maildir_delivered", "event_id": record["event_id"], **HOLD}


def canonical_inputs(args, pins):
    """Read canonical task/run/attempt and the native artifact; never launch a model."""
    from mandor.owner_task import export_review, read_status

    private_dir(args.state_dir)
    expected_run = run_key(pins)
    project = pins["target"]["project_id"]
    proof = read_status(args.state_dir, project, expected_run)
    receipt, data = export_review(args.state_dir, project, expected_run)
    checked = validated_coding(pins, receipt, data)
    need(
        isinstance(proof, dict)
        and proof.get("source") == "mandor_canonical_owner_task"
        and proof.get("project_id") == project
        and proof.get("run_id") == expected_run
        and proof.get("commit_sha") == pins["target"]["head_sha"]
        and proof.get("input_sha256") == pins["input_sha256"]
        and proof.get("model") == pins["model"]
        and proof.get("provider") == pins["provider"]
        and type(proof.get("plugin_revision")) is int
        and proof["plugin_revision"] > 0
        and proof.get("artifact_sha256") == checked["artifact_sha256"]
        and proof.get("receipt_sha256") == digest(receipt)
        and proof.get("attempt_state") == "succeeded"
        and proof.get("step_state") == "succeeded"
        and proof.get("task_state") == "review"
        and proof.get("run_state") == "running"
        and proof.get("gate_state") == "waiting"
        and proof.get("decision") == "HOLD"
        and proof.get("publish_authorized") is False
        and proof.get("release_authorized") is False,
        "canonical_scope_mismatch",
    )
    for key in ("task_id", "run_id", "step_id", "attempt_id"):
        need(
            isinstance(proof.get(key), str) and 1 <= len(proof[key]) <= 160, "invalid_canonical_id"
        )
    return proof, receipt, data, checked


def canonical(args, pins, *, verified=None):
    proof, receipt, data, checked = (
        verified if verified is not None else canonical_inputs(args, pins)
    )
    root = args.session
    for name, val in (("result.txt", data),):
        loc = root / name
        if loc.exists():
            need(private_bytes(loc) == val, "prior_artifact_conflicts")
        else:
            put_bytes(loc, val)
    if not (root / "coding.json").exists():
        write_new_json(root / "coding.json", receipt)
    need(
        read_json(root / "coding.json") == receipt and result(root, pins)[0] == checked,
        "prior_receipt_conflicts",
    )
    witness = {
        "selection_sha256": digest(pins),
        "task_id": proof["task_id"],
        "run_id": proof["run_id"],
        "step_id": proof["step_id"],
        "attempt_id": proof["attempt_id"],
        "artifact_sha256": checked["artifact_sha256"],
        "receipt_sha256": digest(receipt),
        "state": "canonical_review_waiting",
        "source": "mandor_canonical_owner_task",
        "plugin_revision": proof["plugin_revision"],
        **HOLD,
    }
    _latest(root / "canonical.json", witness)
    return witness
