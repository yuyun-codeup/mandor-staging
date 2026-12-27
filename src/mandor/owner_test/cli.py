"""One pinned journey, independently consented operations, and an offline status report."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from mandor.sandbox_config import read_json, validate_observation
from mandor.sandbox_review import digest

from . import steps
from .session import (
    HOLD,
    PROVIDERS,
    JourneyDenied,
    candidate,
    freeze,
    initialize,
    need,
    result,
    selection,
)


def add_parser(commands):
    cmd = commands.add_parser(
        "owner-test", help="guide one owner-operated acceptance journey", allow_abbrev=False
    )
    choices = cmd.add_subparsers(dest="step", required=True)
    choices.add_parser(
        "doctor", help="verify installed owner CLI locally; no credentials or provider calls"
    )
    for name in (
        "init",
        "status",
        "source-observe",
        "code",
        "recover-code",
        "import-canonical",
        "canonical-enqueue",
        "canonical-execute",
        "canonical-reconcile",
        "canonical-desk",
        "verify-restored",
        "specify-record",
        "orca-handoff",
        "registry",
        "webhook-reconcile",
        "archive",
        "s3-put",
        "s3-read",
        "freeze",
        "candidate-observe",
        "draft-prepare",
        "draft-verify",
        "review",
        "notify",
        "desk",
    ):
        p = choices.add_parser(name, allow_abbrev=False)
        p.add_argument("--session", required=True, type=Path)
        if name in ("init", "freeze"):
            p.add_argument("--target", type=Path, required=True)
        if name == "init":
            p.add_argument("--checkout", type=Path, required=True)
            for arg in ("file", "source-sha256", "model"):
                p.add_argument("--" + arg, required=True)
            for arg in ("source-run-id", "source-attempt", "issue"):
                p.add_argument("--" + arg, type=int, required=True)
            p.add_argument("--provider", choices=sorted(PROVIDERS), required=True)
            p.add_argument("--execution-mode", choices=("direct", "canonical"), default="direct")
        if name in (
            "source-observe",
            "candidate-observe",
            "draft-prepare",
            "draft-verify",
            "review",
        ):
            p.add_argument("--allow-github-read", action="store_true")
        if name == "registry":
            p.add_argument("--registry", type=Path, required=True)
        if name == "orca-handoff":
            p.add_argument("--allow-local-read", action="store_true")
        if name == "specify-record":
            for arg in ("registry", "workflow", "ledger"):
                p.add_argument("--" + arg, type=Path, required=True)
            for arg in ("phase", "workflow-sha256", "confirm-artifact"):
                p.add_argument("--" + arg, required=True)
        if name == "webhook-reconcile":
            p.add_argument("--allow-github-read", action="store_true")
            p.add_argument("--store-dir", type=Path, required=True)
        if name == "canonical-enqueue":
            p.add_argument("--plugin-revision", type=int, required=True)
            for item in ("registry", "account-file"):
                p.add_argument("--" + item, type=Path, required=True)
        if name == "canonical-desk":
            p.add_argument("--output", type=Path, required=True)
        if name == "verify-restored":
            p.add_argument("--restored", type=Path, required=True)
            p.add_argument("--archive", type=Path, required=True)
            p.add_argument("--manifest-sha256", required=True)
            p.add_argument("--confirm-artifact", required=True)
        if name in ("import-canonical", "canonical-enqueue", "canonical-desk"):
            p.add_argument("--state-dir", required=True, type=Path)
        if name in ("code", "canonical-execute"):
            p.add_argument("--allow-github-read", action="store_true")
            p.add_argument(
                "--tool", type=Path, help="pinned native asset/archive; never an arbitrary command"
            )
            p.add_argument("--confirm-sha256", required=True)
            for field in ("allow-provider", "share-file", "accept-cost"):
                p.add_argument("--" + field, action="store_true")
        if name in ("archive", "freeze", "draft-prepare", "s3-put", "s3-read"):
            p.add_argument("--confirm-artifact", required=True)
        if name in ("s3-put", "s3-read"):
            for field in ("region", "bucket", "expected-owner", "confirm-bucket"):
                p.add_argument("--" + field, required=True)
            if name == "s3-put":
                p.add_argument("--allow-artifact-upload", action="store_true")
        if name == "freeze":
            for arg in ("run-id", "attempt", "reviewer-id"):
                p.add_argument("--" + arg, type=int, required=True)
            p.add_argument("--base-sha", required=True)
            p.add_argument("--base-branch", required=True)
        if name == "draft-verify":
            p.add_argument("--pr", type=int, required=True)
        if name == "notify":
            p.add_argument("--confirm-event", required=True)
        if name in ("desk", "canonical-desk"):
            p.add_argument("--assets", required=True, type=Path)


def _next(marked, provider, mode):
    if marked["source_actions"] != "provider_observation_succeeded":
        return {
            "step": "source-observe",
            "needs": "existing successful pinned Actions run and explicit GitHub read",
        }
    if marked["coding"] == "unknown_recover_before_retry":
        return {
            "step": "recover-code",
            "needs": "inspect the existing private result and account; never resend automatically",
        }
    if marked["coding"] == "not_run":
        return {
            "step": "canonical-enqueue" if mode == "canonical" else "code",
            "needs": f"choose one {provider} route; sharing and cost consent only for a new run",
        }
    if marked["local_cas"] == "not_run":
        return {
            "step": "archive",
            "needs": "read private result.txt and confirm artifact SHA-256; no network",
        }
    if marked["candidate"] == "not_run":
        return {
            "step": "freeze",
            "needs": "owner chooses whether to share reviewed bytes and manually prepares a separate candidate commit + run",
        }
    if marked["candidate_actions"] != "provider_observation_succeeded":
        return {
            "step": "candidate-observe",
            "needs": "read GitHub candidate run with explicit opt-in",
        }
    if marked["draft"] == "not_run":
        return {
            "step": "draft-prepare",
            "needs": "confirm exact reviewed artifact; bounded GitHub reads only",
        }
    if marked["draft"] == "operator_must_open_draft":
        return {
            "step": "draft-verify",
            "needs": "owner manually opens draft and supplies its actual PR number",
        }
    if marked["github_review"] != "approval_observed":
        return {
            "step": "review",
            "needs": "owner marks PR ready; independent reviewer reviews exact head; refresh GitHub observation",
        }
    if marked["local_notification"] != "local_maildir_no_external_delivery":
        return {"step": "notify", "needs": "confirm exact committed review event; Maildir only"}
    return {
        "step": "operator closeout",
        "needs": "evaluate recorded results and optional feature checks; no automatic release",
    }


def doctor():
    from importlib.metadata import version
    from importlib.util import find_spec

    names = {
        "git_intake": "mandor.codex_source",
        "codex": "mandor.codex_cli",
        "claude": "mandor.claude_cli",
        "grok": "mandor.grok_review",
        "review": "mandor.sandbox_review",
        "draft": "mandor.sandbox_draft",
        "local_maildir": "mandor.sandbox_maildir",
        "s3": "mandor.artifacts.sandbox_s3",
        "canonical_scheduler": "mandor.owner_task",
    }
    return {
        "state": "local_cli_available",
        "mandor_version": version("mandor"),
        "components_installed": {
            key: find_spec(module) is not None for key, module in names.items()
        },
        "network_used": False,
        "provider_verified": False,
        "next": "select owner sandbox + one approved source file; then owner-test init",
        **HOLD,
    }


def status(session, pins):
    marked = {}
    all_steps = (
        "source_actions",
        "coding",
        "local_cas",
        "s3",
        "candidate",
        "candidate_actions",
        "draft",
        "github_review",
        "audit_outbox",
        "local_notification",
        "specify",
        "orca",
        "plugin_registry",
        "canonical_scheduler",
        "canonical_desk",
        "disposable_restore",
        "webhook",
    )
    marked.update((s, "not_run") for s in all_steps)
    for optional in ("specify", "orca", "plugin_registry", "webhook"):
        marked[optional] = "no_bound_evidence_in_this_session"
    initial = pins["target"]

    def observed(name, target, run_id, attempt):
        path = session / f"{name}-actions.json"
        if path.exists():
            obs = validate_observation(read_json(path))
            need(
                all(obs[k] == v for k, v in target.items() if k != "schema")
                and obs["run_id"] == run_id
                and obs["run_attempt"] == attempt,
                "wrong_run",
            )
            return "provider_observation_" + obs["state"]
        return "not_run"

    marked["source_actions"] = observed(
        "source", initial, pins["source_run_id"], pins["source_attempt"]
    )
    if marked["source_actions"] != "not_run":
        steps.check_issue(session, pins)
    if (session / "dispatch.json").exists():
        reservation = read_json(session / "dispatch.json")
        need(
            reservation["selection_sha256"] == digest(pins)
            and reservation["may_have_been_sent"] is True,
            "invalid_direct_admission",
        )
        marked["coding"] = "unknown_recover_before_retry"
    code_sha = None
    if (session / "coding.json").exists():
        r, data = result(session, pins)
        marked["coding"] = "operator_adapter_receipt_review_pending"
        code_sha = r["artifact_sha256"]
        if (session / "archive.json").exists():
            item = read_json(session / "archive.json")
            need(
                item
                == {
                    "source": "private_local_cas",
                    "project_id": initial["project_id"],
                    "selection_sha256": digest(pins),
                    "artifact_sha256": code_sha,
                    "size": len(data),
                    **HOLD,
                },
                "invalid_archive",
            )
            marked["local_cas"] = "local_bytes_verified_at_archive"
        if (session / "s3.json").exists():
            item = read_json(session / "s3.json")
            need(
                item["selection_sha256"] == digest(pins)
                and item["artifact_sha256"] == code_sha
                and item["size"] == len(data)
                and item["publish_authorized"] is False,
                "invalid_s3",
            )
            marked["s3"] = "owner_sandbox_bytes_verified_at_readback"
    if (session / "candidate.json").exists():
        target, c = candidate(session, pins)
        marked["candidate"] = "operator_pinned_not_approval"
        marked["candidate_actions"] = observed("candidate", target, c["run_id"], c["attempt"])
        if (session / "draft-prepare.json").exists():
            r = read_json(session / "draft-prepare.json")
            need(r["status"] == "prepared_only" and r["draft_created"] is False, "invalid_handoff")
            marked["draft"] = "operator_must_open_draft"
            if (session / "draft-verify.json").exists():
                verified = read_json(session / "draft-verify.json")
                need(
                    verified["proposal_sha256"] == r["proposal_sha256"]
                    and type(verified["pr_number"]) is int
                    and verified["pr_number"] != pins["issue"]
                    and verified["status"] == "matching_draft_observed",
                    "draft_scope_mismatch",
                )
                marked["draft"] = "matching_draft_observed_at_readback"
        if (session / "review.json").exists():
            evidence = steps.recent_review(session, pins)
            marked["github_review"] = evidence["observation"]["decision"]
            marked["audit_outbox"] = "locally_recorded_review_event"
            if (session / "notification.json").exists():
                note = read_json(session / "notification.json")
                need(note["external_delivery"] is False, "notification_scope_mismatch")
                marked["local_notification"] = (
                    "local_maildir_no_external_delivery"
                    if note["review_sha256"] == evidence["artifact_sha256"]
                    and note["event_id"] == evidence["event_id"]
                    else "prior_delivery_not_current_event"
                )
    if (session / "canonical.json").exists():
        witness = read_json(session / "canonical.json")
        need(
            witness["selection_sha256"] == digest(pins)
            and witness["artifact_sha256"] == code_sha
            and witness["receipt_sha256"] == digest(read_json(session / "coding.json"))
            and witness["source"] == "mandor_canonical_owner_task"
            and witness["publish_authorized"] is False
            and witness["release_authorized"] is False,
            "canonical_scope_mismatch",
        )
        marked["canonical_scheduler"] = "canonical_task_run_attempt_observed_at_import"
        marked["plugin_registry"] = "revision_pinned_on_canonical_task_not_a_new_invocation"
        for filename, key, state in (
            ("canonical-desk.json", "canonical_desk", "sealed_canonical_graph_read_back"),
            ("canonical-restore.json", "disposable_restore", "fresh_disposable_restore_read_back"),
        ):
            if (session / filename).exists():
                current = read_json(session / filename)
                need(
                    current["selection_sha256"] == digest(pins)
                    and current["canonical_sha256"] == digest(witness)
                    and current["artifact_sha256"] == code_sha
                    and current["state"] == state
                    and all(current[k] is False for k in HOLD),
                    "canonical_observation_mismatch",
                )
                marked[key] = state
    if (session / "plugin.json").exists():
        witness = read_json(session / "plugin.json")
        need(
            witness["selection_sha256"] == digest(pins)
            and witness["native_artifact_sha256"] == code_sha
            and witness["receipt_sha256"] == digest(read_json(session / "coding.json"))
            and witness["state"]
            in (
                "registry_admission_only_not_execution_evidence",
                "registry_admission_bound_to_native_receipt",
            ),
            "invalid_plugin_admission",
        )
        marked["plugin_registry"] = witness["state"]
    if (session / "orca.json").exists():
        witness = read_json(session / "orca.json")
        need(
            witness["selection_sha256"] == digest(pins)
            and witness["artifact_sha256"] == code_sha
            and witness["commit_sha"] == pins["target"]["head_sha"]
            and witness["new_provider_calls"] == 0
            and witness["agent_invoked_by_orca"] is False
            and witness["desktop_source"] == "local_cli",
            "invalid_desktop_witness",
        )
        marked["orca"] = "local_desktop_and_owner_receipt_not_provider_attestation"
    if (session / "specify.json").exists():
        record = read_json(session / "specify.json")
        need(
            record["selection_sha256"] == digest(pins)
            and record["artifact_sha256"] == code_sha
            and record["steps_executed"] == 0
            and record["gates_approved"] == 0,
            "invalid_checkpoint",
        )
        marked["specify"] = "local_phase_artifact_recorded_not_executed"
    if (session / "webhook.json").exists():
        _, bound = candidate(session, pins)
        record = read_json(session / "webhook.json")
        need(
            record["selection_sha256"] == digest(pins)
            and record["candidate_sha256"] == digest(bound)
            and record["wake_up_only"] is True
            and record["internet_origin_verified"] is False
            and record["provenance"] in ("operator_capture", "loopback_received"),
            "invalid_webhook",
        )
        marked["webhook"] = (
            "wake_only_" + record["provenance"] + "_independent_get_" + record["observed_state"]
        )
    from .session import run_key

    next_step = _next(marked, pins["provider"], pins["execution_mode"])
    if (session / "canonical-route.json").exists() and marked["coding"] == "not_run":
        from mandor.owner_task import read_status

        route = read_json(session / "canonical-route.json")
        need(
            pins["execution_mode"] == "canonical"
            and route["selection_sha256"] == digest(pins)
            and route["run_id"] == run_key(pins),
            "canonical_route_mismatch",
        )
        if (Path(route["state_dir"]) / "owner.sqlite").exists():
            try:
                current = read_status(
                    Path(route["state_dir"]), initial["project_id"], run_key(pins)
                )
            except ValueError:
                # Local failure is not evidence that no dispatch happened.
                next_step = {
                    "step": "inspect canonical status",
                    "needs": "route already pinned; use owner-task status, do not dispatch again",
                }
            else:
                st = current["attempt_state"]
                if st == "pending" and (session / "canonical-admission.json").exists():
                    st = "unknown"
                next_step = {
                    "step": "canonical-execute"
                    if st == "pending"
                    else "import-canonical"
                    if st == "succeeded"
                    else "canonical-reconcile",
                    "needs": {
                        "pending": "separate cost, source and network consent",
                        "succeeded": "read existing local result; no provider call",
                    }.get(st, "observe the existing attempt only; never resend"),
                }
    return {
        "coding_run_key": run_key(pins),
        "execution_mode": pins["execution_mode"],
        "state": "acceptance_in_progress",
        "scope": "owner_controlled_records_not_remote_attestation",
        "selection_sha256": digest(pins),
        "selected_provider": pins["provider"],
        "artifact_sha256": code_sha,
        "steps": marked,
        "next": next_step,
        "staging": "not_established",
        "production": "hold",
        **HOLD,
    }


def _s3(args, pins):
    r, data = result(args.session, pins)
    checksum = r["artifact_sha256"]
    need(
        args.confirm_artifact == checksum and args.confirm_bucket == args.bucket,
        "confirm_exact_s3_target",
    )
    common = [
        "--region",
        args.region,
        "--bucket",
        args.bucket,
        "--confirm-bucket",
        args.confirm_bucket,
        "--expected-owner",
        args.expected_owner,
        "--project",
        pins["target"]["project_id"],
        "--sha256",
        checksum,
    ]
    if args.step == "s3-put":
        need(args.allow_artifact_upload, "upload_consent_required")
        proof = steps.invoke(
            [
                "storage-sandbox",
                "put",
                *common,
                "--input",
                args.session / "result.txt",
                "--allow-create",
                "--allow-artifact-upload",
            ],
            allowed=(0, 2),
        )
    else:
        proof = steps.invoke(["storage-sandbox", "read", *common], allowed=(0, 2))
    if proof.get("state") not in ("existing_artifact_verified", "immutable_artifact_verified"):
        # Do not hide ambiguous PUT or advise retry.
        need(
            proof.get("state")
            in ("unknown", "created_unverified", "existing_unverified", "denied"),
            "invalid_storage_result",
        )
        return {**proof, "next": "verify_same_digest_with_s3_read", **HOLD}
    need(
        proof.get("sha256") == checksum
        and proof.get("size") == len(data)
        and proof.get("publish_authorized") is False,
        "storage_digest_mismatch",
    )
    receipt = {
        "selection_sha256": digest(pins),
        "artifact_sha256": checksum,
        "size": len(data),
        "binding_sha256": digest(
            [args.region, args.bucket, args.expected_owner, pins["target"]["project_id"]]
        ),
        **HOLD,
    }
    steps._latest(args.session / "s3.json", receipt)
    return {"state": "s3_bytes_verified", "artifact_sha256": checksum, **HOLD}


def run(args):
    try:
        if args.step == "doctor":
            out = doctor()
        elif args.step == "init":
            out = initialize(args)
        else:
            pins = selection(args.session)
            if args.step == "status":
                out = status(args.session, pins)
            elif args.step in ("code", "recover-code"):
                need(pins["execution_mode"] == "direct", "canonical_route_only")
                if args.step == "code":
                    need(args.allow_github_read, "github_read_opt_in_required")
                    need(
                        status(args.session, pins)["steps"]["source_actions"]
                        == "provider_observation_succeeded",
                        "source_actions_not_verified",
                    )
                if args.step == "code" and not (args.session / "coding.json").exists():
                    steps.check_issue(args.session, pins, read_remote=True)
                out = steps.coding(args, pins, args.step == "recover-code")
            elif args.step.startswith("canonical-") or args.step == "verify-restored":
                from . import canonical

                if args.step == "canonical-desk":
                    out = canonical.desk(args, pins)
                elif args.step == "verify-restored":
                    out = canonical.restore(args, pins)
                else:
                    out = canonical.operation(args, pins)
            elif args.step == "registry":
                from . import optional

                out = optional.registry(args, pins)
            elif args.step == "orca-handoff":
                from . import optional

                out = optional.orca(args, pins)
            elif args.step in ("specify-record", "webhook-reconcile"):
                from . import optional

                out = (
                    optional.specify(args, pins)
                    if args.step == "specify-record"
                    else optional.webhook(args, pins)
                )
            elif args.step == "import-canonical":
                need(pins["execution_mode"] == "canonical", "direct_route_only")
                steps.check_issue(args.session, pins)
                need(
                    status(args.session, pins)["steps"]["source_actions"]
                    == "provider_observation_succeeded",
                    "source_actions_not_verified",
                )
                out = steps.canonical(args, pins)
            elif args.step == "archive":
                out = steps.archive(args, pins)
            elif args.step in ("s3-put", "s3-read"):
                out = _s3(args, pins)
            elif args.step == "freeze":
                cproof, cdata = result(args.session, pins)
                own = read_json(args.session / "archive.json")
                need(
                    own
                    == {
                        "source": "private_local_cas",
                        "project_id": pins["target"]["project_id"],
                        "selection_sha256": digest(pins),
                        "artifact_sha256": cproof["artifact_sha256"],
                        "size": len(cdata),
                        **HOLD,
                    },
                    "archive_first",
                )
                out = freeze(args, pins)
            elif args.step in ("source-observe", "candidate-observe"):
                out = steps.actions(args, pins, args.step.split("-")[0])
            elif args.step == "notify":
                out = steps.notify(args, pins)
            elif args.step == "desk":
                target, c = candidate(args.session, pins)
                need(args.assets.is_absolute(), "absolute_assets_required")
                # A guided argv for the existing UI; printing does not open a port.
                out = {
                    "state": "operator_launch_required",
                    "argv": [
                        sys.executable,
                        "-m",
                        "mandor.dashboard",
                        "--sandbox-observation",
                        str(args.session / "candidate-actions.json"),
                        "--sandbox-config",
                        str(args.session / "candidate-target.json"),
                        "--project",
                        target["project_id"],
                        "--role",
                        "auditor",
                        "--expected-run-id",
                        str(c["run_id"]),
                        "--expected-attempt",
                        str(c["attempt"]),
                        "--assets",
                        str(args.assets),
                    ],
                    **HOLD,
                }
            else:
                out = steps.candidate_action(args, pins)
        print(json.dumps(out, sort_keys=True))
        return (
            2
            if out.get("state")
            in ("denied", "unknown", "created_unverified", "existing_unverified", "failed")
            else 0
        )
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        RecursionError,
        ImportError,
    ) as exc:
        # Raw errors from a CLI, Git, paths, secrets and provider must never cross this boundary.
        print(
            json.dumps(
                {
                    "state": "not_verified",
                    "step": args.step,
                    "reason": str(exc)
                    if isinstance(exc, JourneyDenied)
                    else "input_or_component_unavailable",
                    "next": "inspect_private_state_and_pins_before_retry",
                    **HOLD,
                }
            ),
            file=sys.stderr,
        )
        return 2
