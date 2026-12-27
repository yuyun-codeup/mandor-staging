"""The owner controls draft creation; Mandor only prepares and verifies exact reads."""

import base64
import hashlib
import json
import os

import pytest

from mandor.cli import main
from mandor.sandbox_actions import JOB_NAME, STEP_NAME, WORKFLOW_PATH
from mandor.sandbox_config import CONFIG, OBSERVATION

BASE, HEAD = "a" * 40, "b" * 40
BTREE, HTREE, BLOB = "c" * 40, "d" * 40, "e" * 40
BODY = b"# Change reviewed by operator\n"
HASH = hashlib.sha256(BODY).hexdigest()
PATH = "docs/mandor-pilot.md"
ROOT = "/repos/example/sandbox"
REPO = {"id": 8, "full_name": "Example/Sandbox"}


class API:
    def __init__(self):
        self.calls = []
        self.routes = {
            ROOT: REPO,
            f"{ROOT}/git/commits/{BASE}": {"sha": BASE, "tree": {"sha": BTREE}},
            f"{ROOT}/git/commits/{HEAD}": {"sha": HEAD, "tree": {"sha": HTREE}},
            f"{ROOT}/git/ref/heads/main": {"ref": "refs/heads/main",
                                           "object": {"type": "commit", "sha": BASE}},
            f"{ROOT}/git/ref/heads/pilot": {"ref": "refs/heads/pilot",
                                            "object": {"type": "commit", "sha": HEAD}},
            f"{ROOT}/compare/{BASE}...{HEAD}?per_page=1": {
                "base_commit": {"sha": BASE}, "merge_base_commit": {"sha": BASE},
                "status": "ahead", "behind_by": 0, "ahead_by": 1, "total_commits": 1,
                "commits": [{"sha": HEAD, "parents": [{"sha": BASE}]}],
                "files": [{"status": "added", "filename": PATH, "sha": BLOB}]},
            f"{ROOT}/git/trees/{BTREE}?recursive=1": {"sha": BTREE, "truncated": False, "tree": []},
            f"{ROOT}/git/trees/{HTREE}?recursive=1": {
                "sha": HTREE, "truncated": False, "tree": [
                    {"path": PATH, "sha": BLOB, "type": "blob", "mode": "100644", "size": len(BODY)}
                ]},
            f"{ROOT}/git/blobs/{BLOB}": {"sha": BLOB, "encoding": "base64", "size": len(BODY),
                                         "content": base64.b64encode(BODY).decode()},
            f"{ROOT}/actions/runs/45": {"id": 45, "workflow_id": 12, "run_attempt": 1,
                "repository": REPO, "head_repository": REPO, "head_sha": HEAD, "head_branch": "pilot",
                "event": "workflow_dispatch", "path": WORKFLOW_PATH,
                "status": "completed", "conclusion": "success"},
            f"{ROOT}/actions/runs/45/attempts/1/jobs?per_page=100": {"total_count": 1, "jobs": [
                {"id": 671, "run_id": 45, "head_sha": HEAD, "name": JOB_NAME, "status": "completed",
                 "conclusion": "success", "steps": [{"name": STEP_NAME, "status": "completed",
                                                     "conclusion": "success"}]}]},
            f"{ROOT}/pulls/17": {"number": 17, "id": 55678, "draft": True, "merged": False,
                "changed_files": 1, "state": "open", "base": {"repo": REPO, "ref": "main", "sha": BASE},
                "head": {"repo": REPO, "ref": "pilot", "sha": HEAD}},
        }

    def get(self, path, token):
        assert token == "ghs_fixture"
        self.calls.append(path)
        return 200, json.dumps(self.routes[path]).encode()


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    data = {"schema": CONFIG, "project_id": "lab", "owner": "example", "repo": "sandbox",
            "repository_id": 8, "head_sha": HEAD, "branch": "pilot", "workflow_id": 12}
    obs = {**data, "schema": OBSERVATION, "source": "github-actions", "run_id": 45, "run_attempt": 1,
           "workflow_path": WORKFLOW_PATH, "state": "succeeded", "reason": "acceptance_job_passed",
           "publish_authorized": False, "release_authorized": False}
    conf, report, artifact, proposal = (tmp_path / f for f in ("config","observation","file","proposal"))
    conf.write_text(json.dumps(data))
    report.write_text(json.dumps(obs))
    artifact.write_bytes(BODY)
    os.chmod(artifact, 0o600)
    api = API()
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "ghs_fixture")
    monkeypatch.setattr("mandor.sandbox_github._DirectHttps.get",
                        lambda self, path, *, token: api.get(path, token))
    common = ["--config", str(conf), "--observation", str(report), "--run-id", "45", "--attempt", "1",
              "--proposal", str(proposal), "--artifact", str(artifact), "--allow-network"]
    prep = ["sandbox", "draft-prepare", *common, "--base-branch", "main", "--base-sha", BASE,
            "--path", PATH, "--reviewed-sha256", HASH, "--confirm-reviewed"]
    verify = ["sandbox", "draft-verify", *common, "--pr", "17"]
    return api, prep, verify, artifact, proposal


def test_real_cli_handoff_then_verify_user_created_draft(pilot, capsys):
    api, prep, verify, _, proposal = pilot
    assert main(prep) == 0
    initial = json.loads(capsys.readouterr().out)
    assert initial["compare_url"] == "https://github.com/example/sandbox/compare/main...pilot?expand=1"
    assert initial["draft_created"] is False and initial["status"] == "prepared_only"
    assert proposal.stat().st_mode & 0o077 == 0
    assert f"{ROOT}/pulls/17" not in api.calls
    assert main(verify + ["--proposal-sha256", initial["proposal_sha256"]]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"status": "matching_draft_observed", "pr_number": 17, "pr_id": 55678,
                      "proposal_sha256": initial["proposal_sha256"], "draft_created_by_mandor": False,
                      "publish_authorized": False, "release_authorized": False}


@pytest.mark.parametrize("fault", ["scope","mode","size","digest","more","parents","fork","head",
                                   "base","closed","not_draft","missing_confirm","unsafe_path",
                                   "touched_local","tamper","symlink","wrong_proposal"])
def test_drift_and_false_receipts_denied(pilot, capsys, fault):
    api, prep, verify, artifact, proposal = pilot
    before = fault in {"scope", "mode", "size", "digest", "more", "parents",
                       "missing_confirm","unsafe_path","symlink"}
    if fault == "scope":
        api.routes[ROOT] = {**REPO, "id": 99}
    if fault == "mode":
        api.routes[f"{ROOT}/git/trees/{HTREE}?recursive=1"]["tree"][0]["mode"] = "120000"
    if fault == "size":
        api.routes[f"{ROOT}/git/trees/{HTREE}?recursive=1"]["truncated"] = True
    if fault == "digest":
        api.routes[f"{ROOT}/git/blobs/{BLOB}"]["content"] = base64.b64encode(b"z"*len(BODY)).decode()
    if fault == "more":
        api.routes[f"{ROOT}/compare/{BASE}...{HEAD}?per_page=1"]["files"].append({})
    if fault == "parents":
        api.routes[f"{ROOT}/compare/{BASE}...{HEAD}?per_page=1"]["commits"][0]["parents"].append({})
    if fault == "missing_confirm":
        prep.remove("--confirm-reviewed")
    if fault == "unsafe_path":
        prep[prep.index(PATH)] = ".github/workflows/automation.py"
    if fault == "symlink":
        original = artifact.with_name("original")
        artifact.rename(original)
        artifact.symlink_to(original)
    if before:
        assert main(prep) != 0 and not proposal.exists()
        return
    assert main(prep) == 0
    pin = json.loads(capsys.readouterr().out)["proposal_sha256"]
    draft = api.routes[f"{ROOT}/pulls/17"]
    if fault == "fork":
        draft["head"]["repo"] = {"id": 9, "full_name":"elsewhere/fork"}
    if fault == "head":
        api.routes[f"{ROOT}/git/ref/heads/pilot"]["object"]["sha"] = BASE
    if fault == "base":
        draft["base"]["sha"] = HEAD
    if fault == "closed":
        draft["state"] = "closed"
    if fault == "not_draft":
        draft["draft"] = False
    if fault == "touched_local":
        artifact.write_bytes(b"changed\n")
    if fault == "tamper":
        data = json.loads(proposal.read_text())
        data["draft_created"] = True
        proposal.write_text(json.dumps(data))
    assert main(verify + ["--proposal-sha256", "0"*64 if fault == "wrong_proposal" else pin]) != 0
    assert "matching_draft_observed" not in capsys.readouterr().out
