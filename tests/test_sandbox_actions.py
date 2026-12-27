"""Exercise the sandbox observer boundary without a GitHub account or network."""

from copy import deepcopy

import pytest

from mandor.sandbox_actions import JOB_NAME, STEP_NAME, WORKFLOW_PATH, ObservationError, observe_run

SHA = "abc12345" * 5
TARGET = {
    "repository_id": 8, "workflow_id": 9, "run_id": 27, "attempt": 2, "head_sha": SHA,
    "branch": "pilot",
}


class Client:
    def __init__(self):
        self.row = {
            "id": 27, "repository": {"id": 8}, "head_repository": {"id": 8},
            "workflow_id": 9, "run_attempt": 2, "event": "workflow_dispatch",
            "path": WORKFLOW_PATH, "head_branch": "pilot", "head_sha": SHA,
            "status": "completed", "conclusion": "success", "display_title": "private title",
        }
        self.job = {
            "id": 727, "run_id": 27, "run_attempt": 2, "head_sha": SHA, "name": JOB_NAME,
            "status": "completed", "conclusion": "success",
            "steps": [{"name": STEP_NAME, "status": "completed", "conclusion": "success"}],
        }
        self.jobs = {"total_count": 1, "jobs": [self.job]}
        self.calls = []
        self.recheck = None

    def verify_target(self):
        self.calls.append("verify")

    def get_run(self, run_id):
        assert run_id == 27
        self.calls.append("run")
        if self.recheck is not None and self.calls.count("run") == 2:
            return {**self.row, **self.recheck}
        return deepcopy(self.row)

    def get_jobs(self, run_id, attempt):
        self.calls.append("jobs")
        assert (run_id, attempt) == (27, 2)
        return deepcopy(self.jobs)


@pytest.mark.parametrize("suffix", ["", "@pilot", "@refs/heads/pilot"])
def test_observe_reviewed_workflow_run(suffix):
    client = Client()
    client.row["path"] += suffix
    result = observe_run(client, **TARGET)
    assert result.as_dict() == {
        "repository_id": 8, "workflow_id": 9, "run_id": 27, "attempt": 2,
        "head_sha": SHA, "state": "succeeded", "reason": "acceptance_job_passed",
        "source": "github_actions", "publish_authorized": False,
    }
    assert client.calls == ["verify", "run", "jobs", "run"]


@pytest.mark.parametrize(("field", "value"), [
    ("id", 900), ("repository", {"id": 7}), ("head_repository", {"id": 999}),
    ("workflow_id", 19), ("run_attempt", True), ("head_sha", "0" * 40),
    ("head_branch", "main"), ("event", "pull_request"), ("path", WORKFLOW_PATH + "@main"),
    ("path", ".github/workflows/other.yml"), ("run_attempt", 3),
])
def test_unbound_provider_response_fails_without_reading_jobs(field, value):
    client = Client()
    client.row[field] = value
    with pytest.raises(ObservationError, match="^run_identity_mismatch$"):
        observe_run(client, **TARGET)
    assert client.calls == ["verify", "run"]


@pytest.mark.parametrize(("status", "conclusion", "expected"), [
    ("queued", None, "pending"), ("in_progress", None, "running"),
    ("completed", "cancelled", "failed"), ("completed", "failure", "failed"),
    ("completed", "skipped", "failed"), ("completed", None, "unknown"),
    ("new-status", None, "unknown"), ("queued", "success", "unknown"),
])
def test_non_success_never_requests_jobs_or_dispatches(status, conclusion, expected):
    client = Client()
    client.row.update(status=status, conclusion=conclusion)
    result = observe_run(client, **TARGET)
    assert result.state == expected and not result.publish_authorized
    assert client.calls == ["verify", "run"]


@pytest.mark.parametrize(("field", "value"), [
    ("run_id", 42), ("run_attempt", 3), ("head_sha", "f" * 40),
    ("name", "unrelated"), ("status", "queued"), ("conclusion", "skipped"),
    ("steps", []), ("steps", [False]), ("steps", [{"name": STEP_NAME, "status": "queued"}]),
])
def test_success_requires_positive_attempt_job_and_step_evidence(field, value):
    client = Client()
    client.job[field] = value
    with pytest.raises(ObservationError):
        observe_run(client, **TARGET)
    assert client.calls == ["verify", "run", "jobs"]


@pytest.mark.parametrize("payload", [
    {"total_count": 2, "jobs": []}, {"total_count": 1, "jobs": []}, {"total_count": True},
])
def test_single_job_required(payload):
    client = Client()
    client.jobs = payload
    with pytest.raises(ObservationError, match="^unexpected_job_count$"):
        observe_run(client, **TARGET)


def test_rerun_between_requests_invalidates_success():
    client = Client()
    client.recheck = {"run_attempt": 3}
    with pytest.raises(ObservationError, match="^run_identity_mismatch$"):
        observe_run(client, **TARGET)


@pytest.mark.parametrize(("field", "bad"), [
    ("branch", "unsafe\nref"), ("head_sha", "HEAD"), ("attempt", 0), ("run_id", True),
    ("repository_id", 1.5), ("workflow_id", -3),
])
def test_invalid_operator_target_does_not_touch_transport(field, bad):
    client = Client()
    with pytest.raises(ObservationError, match="^invalid_target$"):
        observe_run(client, **{**TARGET, field: bad})
    assert not client.calls
