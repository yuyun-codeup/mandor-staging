"""Operator-driven draft PR preparation and verification via reads only."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mandor.sandbox_config import (
    CONFIG_KEYS,
    read_json,
    validate_config,
    validate_observation,
    write_new_json,
)


def add_parser(choices: argparse._SubParsersAction) -> None:
    for name in ("draft-prepare", "draft-verify"):
        cmd = choices.add_parser(name, help="prepare or verify a human-created sandbox draft PR",
                                 allow_abbrev=False)
        cmd.add_argument("--config", type=Path, required=True)
        cmd.add_argument("--observation", type=Path, required=True)
        cmd.add_argument("--run-id", type=int, required=True)
        cmd.add_argument("--attempt", type=int, required=True)
        cmd.add_argument("--artifact", type=Path, required=True)
        cmd.add_argument("--proposal", type=Path, required=True)
        cmd.add_argument("--allow-network", action="store_true")
        if name == "draft-prepare":
            cmd.add_argument("--base-branch", required=True)
            cmd.add_argument("--base-sha", required=True)
            cmd.add_argument("--path", required=True, help="one reviewed source/document path")
            cmd.add_argument("--reviewed-sha256", required=True)
            cmd.add_argument("--confirm-reviewed", action="store_true")
        else:
            cmd.add_argument("--proposal-sha256", required=True)
            cmd.add_argument("--pr", required=True, type=int)


def run(args: argparse.Namespace) -> int:
    from mandor.sandbox_cli import _observe
    from mandor.sandbox_draft import (
        DraftGitHub,
        artifact_digest,
        compare_url,
        prepare,
        verify_draft,
    )
    from mandor.sandbox_review import digest

    if not args.allow_network:
        raise ValueError("network opt-in required")
    config = validate_config(read_json(args.config))
    obs = validate_observation(read_json(args.observation))
    if not (
        all(config[k] == obs[k] for k in CONFIG_KEYS - {"schema"}) and obs["state"] == "succeeded"
        and args.run_id == obs["run_id"] and args.attempt == obs["run_attempt"]
    ):
        raise ValueError("wrong successful run")
    local = artifact_digest(args.artifact)
    prior = None
    if args.sandbox_action == "draft-prepare":
        if not args.confirm_reviewed or local != args.reviewed_sha256:
            raise ValueError("independently reviewed hash and explicit confirmation required")
        base, base_branch, path, reviewed = args.base_sha, args.base_branch, args.path, args.reviewed_sha256
    else:
        prior = read_json(args.proposal)
        if (not isinstance(prior, dict) or digest(prior) != args.proposal_sha256
                or prior.get("config_sha256") != digest(config) or prior.get("artifact_sha256") != local):
            raise ValueError("untrusted or mismatched proposal")
        base, base_branch, path, reviewed = (prior[k] for k in ("base", "base_branch", "path", "artifact_sha256"))
    # Revalidate credential visibility, run, workflow, attempt and actual job evidence.
    if _observe(config, args.run_id, args.attempt) != obs:
        raise ValueError("refresh the run observation")
    client = DraftGitHub(config["owner"], config["repo"], config["repository_id"], config["head_sha"])
    client.verify_target()
    proposal = prepare(client, config, obs, base=base, base_branch=base_branch,
                       path=path, reviewed=reviewed, local_digest=local)
    if args.sandbox_action == "draft-prepare":
        write_new_json(args.proposal, proposal)
        output = {"status": "prepared_only", "proposal_sha256": digest(proposal),
                  "compare_url": compare_url(config, base_branch), "draft_created": False,
                  "publish_authorized": False, "release_authorized": False}
    else:
        if prior != proposal:
            raise ValueError("prepared proposal changed")
        output = verify_draft(client, config, proposal, args.pr)
    print(json.dumps(output, sort_keys=True))
    return 0
