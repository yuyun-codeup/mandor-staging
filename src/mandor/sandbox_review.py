"""Observe a pinned issue, pull request and independent review; grant no authority."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from mandor.sandbox_github import SandboxGitHub


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= 2**53 - 1:
        raise ValueError("invalid provider identifier")
    return value


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("invalid provider object")
    return value


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _matches_name(value: object, name: str) -> bool:
    return type(value) is str and value.isascii() and value.lower() == name.lower()


def _pull_identity(pr: dict, config: dict, number: int) -> tuple[int, int]:
    name = f"{config['owner']}/{config['repo']}"
    for side in ("base", "head"):
        repo = _mapping(_mapping(pr.get(side)).get("repo"))
        if _id(repo.get("id")) != config["repository_id"] or not _matches_name(
            repo.get("full_name"), name
        ):
            raise ValueError("foreign pull request")
    if not (
        _id(pr.get("number")) == number and pr.get("state") == "open"
        and pr.get("draft") is False and pr.get("merged") is False
        and pr["head"].get("sha") == config["head_sha"]
        and pr["head"].get("ref") == config["branch"]
    ):
        raise ValueError("pull request binding changed")
    return _id(pr.get("id")), _id(_mapping(pr.get("user")).get("id"))


def _review_decision(rows: list, reviewer: int, sha: str, pull_url: str) -> tuple[str, int | None]:
    """Latest decisive review per account; never look backwards for a matching approval."""
    latest: dict[int, tuple[str, str, int, datetime]] = {}
    seen: set[int] = set()
    for value in rows:
        row = _mapping(value)
        identity = _id(row.get("id"))
        if identity in seen or not _matches_name(row.get("pull_request_url"), pull_url):
            raise ValueError("duplicate or foreign review")
        seen.add(identity)
        user = _mapping(row.get("user"))
        actor = _id(user.get("id"))
        if actor == reviewer and user.get("type") != "User":
            raise ValueError("reviewer is not an individual account")
        state = row.get("state")
        if state in ("COMMENTED", "PENDING"):
            continue
        if state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            raise ValueError("unsupported review state")
        reviewed = row.get("commit_id")
        when = row.get("submitted_at")
        if not (
            type(reviewed) is str and re.fullmatch(r"[0-9a-f]{40}", reviewed)
            and type(when) is str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", when)
        ):
            raise ValueError("invalid review binding")
        submitted = datetime.fromisoformat(when).astimezone(UTC)
        if actor in latest and latest[actor][3] >= submitted:
            raise ValueError("ambiguous review order")
        latest[actor] = (state, reviewed, identity, submitted)
    if any(actor != reviewer and item[0] == "CHANGES_REQUESTED" for actor, item in latest.items()):
        return "other_changes_requested", None
    if reviewer not in latest:
        return "no_review", None
    state, reviewed, identity, _ = latest[reviewer]
    if reviewed != sha:
        return "stale_review", identity
    return {"APPROVED": "approval_observed", "CHANGES_REQUESTED": "changes_requested",
            "DISMISSED": "dismissed"}[state], identity


def observe_review(
    client: SandboxGitHub, config: dict, observation: dict, *,
    issue_number: int, pr_number: int, reviewer_id: int,
) -> dict:
    """Call after fresh Actions observation. All outputs are allowlisted, no provider text."""
    issue_number, pr_number, reviewer_id = map(_id, (issue_number, pr_number, reviewer_id))
    name = f"{config['owner']}/{config['repo']}"
    api = f"https://api.github.com/repos/{name}"
    issue = client.get_issue(issue_number)
    if (
        issue_number == pr_number or "pull_request" in issue or _id(issue.get("number")) != issue_number
        or not _matches_name(issue.get("repository_url"), api)
        or issue.get("state") not in ("open", "closed")
    ):
        raise ValueError("issue binding mismatch")
    issue_id = _id(issue.get("id"))
    pr_id, author = _pull_identity(client.get_pull(pr_number), config, pr_number)
    if author == reviewer_id:
        raise ValueError("reviewer must differ from author")
    pull_url = f"{api}/pulls/{pr_number}"
    decision, review_id = _review_decision(client.get_reviews(pr_number), reviewer_id,
                                           config["head_sha"], pull_url)
    if _pull_identity(client.get_pull(pr_number), config, pr_number) != (pr_id, author):
        raise ValueError("pull request changed")
    return {
        "schema": "mandor.sandbox.review.v1", "project_id": config["project_id"],
        "repository_id": config["repository_id"], "head_sha": config["head_sha"],
        "workflow_id": config["workflow_id"], "run_id": observation["run_id"],
        "run_attempt": observation["run_attempt"], "run_state": observation["state"],
        "observation_canonical_sha256": digest(observation),
        "issue_number": issue_number, "issue_id": issue_id, "issue_state": issue["state"],
        "pr_number": pr_number, "pr_id": pr_id, "pr_author_id": author,
        "reviewer_id": reviewer_id, "review_id": review_id, "decision": decision,
        "association": "operator_bound", "publish_authorized": False, "release_authorized": False,
    }
