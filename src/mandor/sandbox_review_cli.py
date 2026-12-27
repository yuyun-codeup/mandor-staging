"""Operator-controlled read-only GitHub review ingestion and local commit."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mandor.sandbox_config import CONFIG_KEYS, read_json, validate_config, validate_observation


def add_parser(choices: argparse._SubParsersAction) -> None:
    cmd = choices.add_parser("review", help="observe one GitHub issue, PR and reviewer account",
                             allow_abbrev=False)
    cmd.add_argument("--config", type=Path, required=True)
    cmd.add_argument("--observation", type=Path, required=True)
    cmd.add_argument("--store-dir", type=Path, required=True,
                     help="dedicated private directory on a trusted local filesystem")
    for name in ("run-id", "attempt", "issue", "pr", "reviewer-id"):
        cmd.add_argument("--" + name, type=int, required=True)
    cmd.add_argument("--allow-network", action="store_true", help="allow fixed GitHub GET routes")


def run(args: argparse.Namespace) -> int:
    """Exceptions are caught and redacted by the sandbox CLI boundary."""
    from mandor.sandbox_review import _id, digest, observe_review
    from mandor.sandbox_review_store import open_store, record, revision

    if not args.allow_network:
        raise ValueError("network opt-in required")
    config = validate_config(read_json(args.config))
    observation = validate_observation(read_json(args.observation))
    if any(config[k] != observation[k] for k in CONFIG_KEYS - {"schema"}):
        raise ValueError("wrong observation")
    ids = tuple(map(_id, (args.run_id, args.attempt, args.issue, args.pr, args.reviewer_id)))
    if ids[:2] != (observation["run_id"], observation["run_attempt"]) or ids[2] == ids[3]:
        raise ValueError("wrong run or issue")
    from mandor.sandbox_actions import observe_run
    from mandor.sandbox_github import SandboxGitHub

    client = SandboxGitHub(config["owner"], config["repo"], config["repository_id"],
                           config["head_sha"])
    scope = digest({"config": config, "selection": ids})
    with open_store(args.store_dir) as store:
        before = revision(store, scope)
        current = observe_run(client, repository_id=config["repository_id"],
                              workflow_id=config["workflow_id"], head_sha=config["head_sha"],
                              branch=config["branch"], run_id=ids[0], attempt=ids[1]).as_dict()
        expected = {"source": "github_actions", "repository_id": config["repository_id"],
                    "workflow_id": config["workflow_id"], "head_sha": config["head_sha"],
                    "run_id": ids[0], "attempt": ids[1], "state": observation["state"],
                    "reason": observation["reason"], "publish_authorized": False}
        if not all(type(current.get(k)) is type(v) and current[k] == v for k, v in expected.items()):
            raise ValueError("refresh the Actions observation before review")
        report = observe_review(client, config, observation, issue_number=ids[2],
                                pr_number=ids[3], reviewer_id=ids[4])
        seq, replay = record(store, scope, before, report)
    print(json.dumps({"observation": report, "artifact_sha256": digest(report),
                      "sequence": seq, "event_id": f"review-event-{scope}-{seq}", "replay": replay}, sort_keys=True))
    return 0
