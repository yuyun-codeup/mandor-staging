"""Operator entry points for an explicitly selected, read-only sandbox observation."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from mandor.sandbox_config import (
    CONFIG,
    OBSERVATION,
    WORKFLOW,
    read_json,
    validate_config,
    validate_observation,
    write_new_json,
)


def add_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("sandbox", help="inspect one operator-run GitHub sandbox workflow",
                                 allow_abbrev=False)
    choices = parser.add_subparsers(dest="sandbox_action", required=True)
    from mandor import sandbox_webhook_cli

    sandbox_webhook_cli.add_parser(choices)
    from mandor import sandbox_draft_cli

    sandbox_draft_cli.add_parser(choices)
    from mandor import sandbox_maildir_cli

    sandbox_maildir_cli.add_parser(choices)
    from mandor import sandbox_review_cli

    sandbox_review_cli.add_parser(choices)
    for name, help_text in (
        ("init", "write a new secret-free template (offline)"),
        ("doctor", "validate local configuration only (offline)"),
        ("observe", "read the pinned GitHub Actions run; never dispatch a workflow"),
    ):
        command = choices.add_parser(name, help=help_text, allow_abbrev=False)
        command.add_argument("--config", type=Path, required=True)
        if name == "observe":
            command.add_argument("--run-id", type=int, required=True)
            command.add_argument("--attempt", type=int, required=True)
            command.add_argument("--evidence", type=Path, required=True,
                                 help="new private JSON file in a trusted directory")
            command.add_argument("--allow-network", action="store_true",
                                 help="opt in to read-only requests to api.github.com")


class _ProviderDenied(Exception):
    """Only application-owned enumerated codes may cross the CLI boundary."""


_PROVIDER_CODES = frozenset({
    "response_encoding", "transport_timeout", "response_too_large", "invalid_target",
    "invalid_installation_token", "request_limit", "transport_error", "access_denied",
    "not_found", "rate_limited", "redirect_denied", "provider_error", "invalid_response",
    "repository_mismatch", "commit_mismatch", "unverified_run", "unverified_attempt",
    "incomplete_jobs", "unexpected_job_count", "job_evidence_mismatch",
    "step_evidence_mismatch", "run_identity_mismatch", "run_changed",
})


def _observe(config: dict[str, Any], run_id: int, attempt: int) -> dict[str, Any]:
    # Lazy import: offline operations never construct a provider or load credentials.
    from mandor.sandbox_actions import ObservationError, observe_run
    from mandor.sandbox_github import SandboxGitHub, SandboxGitHubError

    try:
        client = SandboxGitHub(config["owner"], config["repo"], config["repository_id"],
                               config["head_sha"])
        observation = observe_run(client, repository_id=config["repository_id"],
                                  head_sha=config["head_sha"], branch=config["branch"],
                                  workflow_id=config["workflow_id"], run_id=run_id, attempt=attempt)
    except (SandboxGitHubError, ObservationError) as exc:
        code = exc.code
        raise _ProviderDenied(
            code if type(code) is str and code in _PROVIDER_CODES else "provider_error"
        ) from None
    result = observation.as_dict()
    # Do not serialize raw provider responses or trust unexpected identity/authority fields.
    expected = {
        "source": "github_actions", "repository_id": config["repository_id"],
        "workflow_id": config["workflow_id"], "head_sha": config["head_sha"],
        "run_id": run_id, "attempt": attempt, "publish_authorized": False,
    }
    if not all(type(result.get(k)) is type(v) and result[k] == v for k, v in expected.items()):
        raise ValueError("provider observation binding mismatch")
    return validate_observation({
        **config, "schema": OBSERVATION, "source": "github-actions", "workflow_path": WORKFLOW,
        "run_id": run_id, "run_attempt": attempt, "state": result["state"],
        "reason": result["reason"], "publish_authorized": False, "release_authorized": False,
    })


def preflight_observation(config: dict[str, Any], args: argparse.Namespace) -> None:
    validate_config(config)
    if args.allow_network is not True:
        raise ValueError("network consent required")
    if not all(type(x) is int and 0 < x <= 2**53 - 1 for x in (args.run_id, args.attempt)):
        raise ValueError("invalid run binding")
    if os.path.lexists(args.evidence):
        raise FileExistsError()


def execute_observation(config: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """Shared native observer; consume the validated in-memory target, not a reread path."""
    preflight_observation(config, args)
    report = _observe(config, args.run_id, args.attempt)
    write_new_json(args.evidence, report)
    return report


def run(args: argparse.Namespace) -> int:
    try:
        if args.sandbox_action in {"webhook-capture", "webhook-listen", "webhook-reconcile"}:
            from mandor import sandbox_webhook_cli

            return sandbox_webhook_cli.run(args)
        if args.sandbox_action in {"draft-prepare", "draft-verify"}:
            from mandor import sandbox_draft_cli

            return sandbox_draft_cli.run(args)
        if args.sandbox_action in {"notify-init", "notify"}:
            from mandor import sandbox_maildir_cli

            return sandbox_maildir_cli.run(args)
        if args.sandbox_action == "review":
            from mandor import sandbox_review_cli

            return sandbox_review_cli.run(args)
        if args.sandbox_action == "init":
            write_new_json(args.config, {
                "schema": CONFIG, "project_id": "my-sandbox", "owner": "YOUR-ORG",
                "repo": "YOUR-SANDBOX", "repository_id": 0, "workflow_id": 0,
                "branch": "main", "head_sha": "REPLACE_WITH_REVIEWED_40_CHAR_SHA",
            })
            print("Template created. Replace placeholder values before running doctor.")
            return 0
        config = validate_config(read_json(args.config))
        if args.sandbox_action == "doctor":
            print(json.dumps({"configuration_valid": True, "network_used": False,
                              "provider_verified": False, "release_authorized": False}))
            return 0
        if not args.allow_network:
            print("mandor: observe requires explicit --allow-network", file=sys.stderr)
            return 2
        report = execute_observation(config, args)
        print(json.dumps({"state": report["state"], "reason": report["reason"],
                          "evidence_written": True, "release_authorized": False}, sort_keys=True))
        return {"succeeded": 0, "failed": 1}.get(report["state"], 3)
    except _ProviderDenied as exc:
        print(f"mandor: sandbox read denied: {exc}", file=sys.stderr)
    except FileExistsError:
        print("mandor: destination exists; choose a new file", file=sys.stderr)
    except (OSError, ValueError, RecursionError):
        print("mandor: invalid sandbox binding, provider observation, or local file", file=sys.stderr)
    except Exception:  # noqa: BLE001 - provider details may contain sensitive diagnostics.
        print("mandor: sandbox observation unavailable; check token scope and pinned IDs",
              file=sys.stderr)
    return 1
