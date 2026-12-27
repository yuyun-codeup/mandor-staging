"""Observe an operator-dispatched, reviewed GitHub sandbox workflow; never write."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol


WORKFLOW_PATH = ".github/workflows/mandor-sandbox-acceptance.yml"
JOB_NAME = "Mandor sandbox acceptance"
STEP_NAME = "Check runner arithmetic"


class ReadClient(Protocol):
    def verify_target(self) -> None: ...
    def get_run(self, run_id: int) -> dict: ...
    def get_jobs(self, run_id: int, attempt: int) -> dict: ...


class ObservationError(ValueError):
    """Report a bounded code, never raw provider content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ActionObservation:
    repository_id: int
    workflow_id: int
    run_id: int
    attempt: int
    head_sha: str
    state: str
    reason: str

    @property
    def publish_authorized(self) -> bool:
        return False

    def as_dict(self) -> dict[str, str | int | bool]:
        return {
            "source": "github_actions",
            "repository_id": self.repository_id,
            "workflow_id": self.workflow_id,
            "run_id": self.run_id,
            "attempt": self.attempt,
            "head_sha": self.head_sha,
            "state": self.state,
            "reason": self.reason,
            "publish_authorized": False,
        }


def _id(value: object) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _same_id(actual: object, expected: int) -> bool:
    return _id(actual) and actual == expected


def _repo_matches(value: object, expected: int) -> bool:
    return isinstance(value, dict) and _same_id(value.get("id"), expected)


def _job_passed(payload: dict, run_id: int, attempt: int, head_sha: str) -> None:
    if not isinstance(payload, dict) or not _same_id(payload.get("total_count"), 1):
        raise ObservationError("unexpected_job_count")
    jobs = payload.get("jobs")
    if not isinstance(jobs, list) or len(jobs) != 1 or not isinstance(jobs[0], dict):
        raise ObservationError("unexpected_job_count")
    job = jobs[0]
    if (
        not _id(job.get("id"))
        or not _same_id(job.get("run_id"), run_id)
        or ("run_attempt" in job and not _same_id(job["run_attempt"], attempt))
        or job.get("head_sha") != head_sha
        or job.get("name") != JOB_NAME
        or job.get("status") != "completed"
        or job.get("conclusion") != "success"
    ):
        raise ObservationError("job_evidence_mismatch")
    steps = job.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 16:
        raise ObservationError("step_evidence_mismatch")
    if not all(isinstance(step, dict) for step in steps):
        raise ObservationError("step_evidence_mismatch")
    named = [step for step in steps if step.get("name") == STEP_NAME]
    if len(named) != 1 or (named[0].get("status"), named[0].get("conclusion")) != (
        "completed", "success"
    ):
        raise ObservationError("step_evidence_mismatch")


def observe_run(
    client: ReadClient,
    *,
    repository_id: int,
    head_sha: str,
    branch: str,
    workflow_id: int,
    run_id: int,
    attempt: int,
) -> ActionObservation:
    """Read one pinned run. Re-observe the same IDs, never redispatch implicitly."""
    if not all(_id(value) for value in (repository_id, workflow_id, run_id, attempt)):
        raise ObservationError("invalid_target")
    if not isinstance(head_sha, str) or not re.fullmatch("[0-9a-f]{40}", head_sha):
        raise ObservationError("invalid_target")
    if (
        not isinstance(branch, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", branch)
        or any(s in branch for s in ("..", "//"))
        or branch.endswith(("/", ".", ".lock"))
    ):
        raise ObservationError("invalid_target")
    valid_paths = (WORKFLOW_PATH, f"{WORKFLOW_PATH}@{branch}", f"{WORKFLOW_PATH}@refs/heads/{branch}")

    def read_bound_run() -> dict:
        row = client.get_run(run_id)
        if (
            not isinstance(row, dict)
            or not _same_id(row.get("id"), run_id)
            or not _same_id(row.get("workflow_id"), workflow_id)
            or not _same_id(row.get("run_attempt"), attempt)
            or not _repo_matches(row.get("repository"), repository_id)
            or not _repo_matches(row.get("head_repository"), repository_id)
            or row.get("head_sha") != head_sha
            or row.get("head_branch") != branch
            or row.get("event") != "workflow_dispatch"
            or row.get("path") not in valid_paths
        ):
            raise ObservationError("run_identity_mismatch")
        return row

    client.verify_target()
    row = read_bound_run()
    status, conclusion = row.get("status"), row.get("conclusion")
    if status in ("queued", "waiting", "requested", "pending") and conclusion is None:
        state, reason = "pending", "awaiting_runner"
    elif status == "in_progress" and conclusion is None:
        state, reason = "running", "runner_active"
    elif status == "completed" and conclusion == "success":
        _job_passed(client.get_jobs(run_id, attempt), run_id, attempt, head_sha)
        # Reading the current run a second time detects an intervening re-run.
        confirmed = read_bound_run()
        if (confirmed.get("status"), confirmed.get("conclusion")) != ("completed", "success"):
            raise ObservationError("run_changed")
        state, reason = "succeeded", "acceptance_job_passed"
    elif status == "completed" and conclusion in (
        "failure", "timed_out", "cancelled", "action_required", "startup_failure",
        "skipped", "neutral", "stale",
    ):
        state, reason = "failed", "run_not_successful"
    else:
        state, reason = "unknown", "unrecognized_run_state"
    return ActionObservation(repository_id, workflow_id, run_id, attempt, head_sha, state, reason)
