"""The sandbox UI reads one bounded local observation; it cannot grant authority."""

import json
from pathlib import Path

import pytest

from mandor.dashboard.model import Denied, Missing
from mandor.dashboard.pilot import SandboxDesk
from mandor.dashboard.snapshot import Unavailable
from mandor.project_access import Role


def inputs(root: Path):
    target = {
        "project_id": "test-qa",
        "owner": "example",
        "repo": "review",
        "repository_id": 11,
        "head_sha": "a" * 40,
        "branch": "main",
        "workflow_id": 101,
    }
    config = dict(schema="mandor.sandbox.config.v1", **target)
    report = dict(
        schema="mandor.sandbox.observation.v1",
        source="github-actions",
        **target,
        workflow_path=".github/workflows/mandor-sandbox-acceptance.yml",
        run_id=812,
        run_attempt=2,
        state="succeeded",
        reason="acceptance_job_passed",
        publish_authorized=False,
        release_authorized=False,
    )
    cfg, obs = root / "config.json", root / "observation.json"
    cfg.write_text(json.dumps(config))
    obs.write_text(json.dumps(report))
    return cfg, obs, report


def test_scope_and_pinning(tmp_path):
    cfg, obs, report = inputs(tmp_path)
    desk = SandboxDesk.load(cfg, obs, "test-qa", Role.AUDITOR, 812, 2)
    obs.write_text("changed after capture")
    assert desk.overview() == {
        "schema": 1,
        "mode": "sandbox_observation",
        "role": "auditor",
        "state": "succeeded",
        "reason": "acceptance_job_passed",
        "attempt": 2,
        "pin": "a" * 12,
        "publish_authorized": False,
        "release_authorized": False,
    }
    with pytest.raises(Missing):
        desk.records("runs")
    assert report["owner"] not in json.dumps(desk.overview())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("owner", "other"),
        ("repo", "other"),
        ("repository_id", 52),
        ("branch", "other"),
        ("head_sha", "b" * 40),
        ("workflow_id", 50),
        ("run_id", 813),
        ("run_attempt", 3),
        ("project_id", "test-foreign"),
        ("release_authorized", True),
        ("extra", "secret"),
        ("reason", "awaiting_runner"),
        ("schema", "unknown"),
    ],
)
def test_mismatch_never_projects_data(tmp_path, key, value):
    cfg, obs, report = inputs(tmp_path)
    obs.write_text(json.dumps(report | {key: value}))
    with pytest.raises((Denied, Unavailable)):
        SandboxDesk.load(cfg, obs, "test-qa", Role.OPERATOR, 812, 2)


@pytest.mark.parametrize("role", [Role.WORKER, Role.REVIEWER])
def test_denied_role_does_not_read_files(tmp_path, role):
    with pytest.raises(Denied):
        SandboxDesk.load(tmp_path / "missing", tmp_path / "missing", "test-qa", role, 812, 2)


def test_other_project_and_unsafe_path(tmp_path):
    cfg, obs, _ = inputs(tmp_path)
    with pytest.raises(Denied):
        SandboxDesk.load(cfg, obs, "other", Role.AUDITOR, 812, 2)
    link = tmp_path / "link"
    link.symlink_to(obs)
    with pytest.raises(Unavailable):
        SandboxDesk.load(cfg, link, "test-qa", Role.AUDITOR, 812, 2)
