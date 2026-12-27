"""Read-only GitHub review observations at the operator CLI and durable store boundary."""

import json
import os
import sqlite3

import pytest

from mandor.sandbox_config import CONFIG, OBSERVATION, WORKFLOW
from mandor.sandbox_github import SandboxGitHub, SandboxGitHubError
from mandor.sandbox_review import _review_decision, digest, observe_review
from mandor.sandbox_review_store import open_store, record, revision

SHA = "ab" * 20
NAME = "example/sandbox"
ROOT = f"/repos/{NAME}"
API = "https://api.github.com" + ROOT
CONFIG_DATA = {"schema": CONFIG, "project_id": "lab", "owner": "example", "repo": "sandbox",
               "repository_id": 7, "head_sha": SHA, "branch": "pilot", "workflow_id": 21}
OBS = {**CONFIG_DATA, "schema": OBSERVATION, "workflow_path": WORKFLOW, "run_id": 81,
       "source": "github-actions", "run_attempt": 2, "state": "succeeded",
       "reason": "acceptance_job_passed", "publish_authorized": False, "release_authorized": False}


def review(number=3, state="APPROVED", actor=14, commit=SHA):
    return {"id": number, "user": {"id": actor, "type": "User"}, "state": state,
            "submitted_at": f"2026-01-01T00:00:{number:02d}Z", "commit_id": commit,
            "pull_request_url": f"{API}/pulls/2", "body": "not-for-report"}


class Read:
    def __init__(self):
        repo = {"id": 7, "full_name": NAME}
        self.routes = {
            ROOT: repo, f"{ROOT}/git/commits/{SHA}": {"sha": SHA},
            f"{ROOT}/issues/1": {"number": 1, "id": 1001, "state": "open", "repository_url": API,
                                 "body": "not-for-report"},
            f"{ROOT}/pulls/2": {"number": 2, "id": 1002, "state": "open", "draft": False,
                                "merged": False, "user": {"id": 13}, "base": {"repo": repo},
                                "head": {"repo": repo, "sha": SHA, "ref": "pilot"}},
            f"{ROOT}/pulls/2/reviews?per_page=100": [review()],
            f"{ROOT}/actions/runs/81": {"id": 81, "workflow_id": 21, "run_attempt": 2,
                                         "repository": repo, "head_repository": repo,
                                         "head_sha": SHA, "head_branch": "pilot",
                                         "event": "workflow_dispatch", "path": WORKFLOW,
                                         "status": "completed", "conclusion": "success"},
            f"{ROOT}/actions/runs/81/attempts/2/jobs?per_page=100": {
                "total_count": 1, "jobs": [{"id": 4, "run_id": 81, "run_attempt": 2,
                    "head_sha": SHA, "name": "Mandor sandbox acceptance", "status": "completed",
                    "conclusion": "success", "steps": [{"name": "Check runner arithmetic",
                    "status": "completed", "conclusion": "success"}]}]},
        }
        self.calls = []

    def get(self, path, *, token):
        assert token == "ghs_fixture"
        self.calls.append(path)
        return 200, json.dumps(self.routes[path]).encode()


def test_cli_reopens_links_and_retracts(monkeypatch, tmp_path, capsys):
    from mandor.cli import main

    read = Read()
    monkeypatch.setattr("mandor.sandbox_github._DirectHttps.get",
                        lambda self, path, *, token: read.get(path, token=token))
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "ghs_fixture")
    conf, obs, directory = (tmp_path / x for x in ("config", "obs", "private"))
    conf.write_text(json.dumps(CONFIG_DATA))
    obs.write_text(json.dumps(OBS))
    cmd = ["sandbox", "review", "--config", str(conf), "--observation", str(obs), "--store-dir",
           str(directory), "--issue", "1", "--pr", "2", "--reviewer-id", "14", "--run-id", "81",
           "--attempt", "2"]
    assert main(cmd) != 0
    assert not directory.exists() and not read.calls
    capsys.readouterr()
    cmd.append("--allow-network")

    def invoke():
        assert main(cmd) == 0
        raw = capsys.readouterr().out
        assert "not-for-report" not in raw
        return json.loads(raw)

    approved = invoke()
    assert approved["sequence"] == 1 and approved["replay"] is False
    report = approved["observation"]
    assert report["decision"] == "approval_observed"
    assert report["issue_id"] == 1001 and report["pr_id"] == 1002
    assert report["release_authorized"] is report["publish_authorized"] is False
    assert report["observation_canonical_sha256"] == digest(OBS)
    assert invoke()["replay"] is True
    read.routes[f"{ROOT}/pulls/2/reviews?per_page=100"][0]["state"] = "DISMISSED"
    dismissed = invoke()
    assert dismissed["observation"]["decision"] == "dismissed" and dismissed["sequence"] == 2
    con = sqlite3.connect(directory / "mandor-review.sqlite")
    try:
        for table, expected in (("tasks", 0), ("runs", 0), ("sandbox_review_tasks", 1),
                                ("sandbox_review_runs", 1), ("artifacts", 2), ("audit_records", 2),
                                ("sandbox_review_bytes", 2), ("outbox_events", 2), ("publish_operations", 0)):
            assert con.execute(f"SELECT count(*) FROM {table}").fetchone() == (expected,)
        body = con.execute("SELECT content FROM sandbox_review_bytes WHERE digest=?",
                           (approved["artifact_sha256"],)).fetchone()[0]
        assert json.loads(body) == report
        events = con.execute("SELECT project_id,event_type,payload_json FROM outbox_events "
                             "ORDER BY event_id").fetchall()
        assert all(row[:2] == ("lab", "sandbox.review.observed") for row in events)
        payload = json.loads(events[0][2])
        assert payload == {"scope_sha256": payload["scope_sha256"], "sequence": 1,
                           "artifact_sha256": approved["artifact_sha256"],
                           "decision": "approval_observed", "publish_authorized": False}
    finally:
        con.close()


@pytest.mark.parametrize(("rows", "expected"), [
    ([review(), review(4, "CHANGES_REQUESTED")], "changes_requested"),
    ([review(), review(4, commit="ef" * 20)], "stale_review"),
    ([review(2), review(3, "DISMISSED")], "dismissed"),
    ([review(2), review(3, "COMMENTED")], "approval_observed"),
    ([review(2), review(3, "CHANGES_REQUESTED", actor=15)], "other_changes_requested"),
    ([review(actor=15)], "no_review"),
])
def test_latest_decisive_review(rows, expected):
    assert _review_decision(rows, 14, SHA, f"{API}/pulls/2")[0] == expected


@pytest.mark.parametrize("failure", [
    "foreign_issue", "pr_as_issue", "fork", "pr_drift", "self_review", "bot",
    "truncated", "ambiguous", "foreign_review", "wrong_run_report",
])
def test_binding_denials(failure, monkeypatch, tmp_path):
    from mandor.sandbox_review_cli import run

    read = Read()
    reviewer = 14
    issue = read.routes[f"{ROOT}/issues/1"]
    pr = read.routes[f"{ROOT}/pulls/2"]
    reviews = read.routes[f"{ROOT}/pulls/2/reviews?per_page=100"]
    if failure == "foreign_issue":
        issue["repository_url"] = "https://api.github.com/repos/other/sandbox"
    if failure == "pr_as_issue":
        issue["pull_request"] = {}
    if failure == "fork":
        pr["head"]["repo"] = {"id": 8, "full_name": "foreign/fork"}
    if failure == "pr_drift":
        pr["head"]["sha"] = "cd" * 20
    if failure == "self_review":
        reviewer = 13
    if failure == "bot":
        reviews[0]["user"]["type"] = "Bot"
    if failure == "truncated":
        reviews.extend([review()] * 99)
    if failure == "ambiguous":
        reviews.extend([review()])
    if failure == "foreign_review":
        reviews[0]["pull_request_url"] = f"{API}/pulls/3"
    if failure == "wrong_run_report":
        from argparse import Namespace

        conf, obs = tmp_path / "config", tmp_path / "observation"
        conf.write_text(json.dumps(CONFIG_DATA))
        obs.write_text(json.dumps({**OBS, "run_id": 82}))
        with pytest.raises(ValueError, match="wrong run"):
            run(Namespace(config=conf, observation=obs, store_dir=tmp_path / "unused",
                          run_id=81, attempt=2, issue=1, pr=2, reviewer_id=14, allow_network=True))
        assert not (tmp_path / "unused").exists()
        return
    client = SandboxGitHub("example", "sandbox", 7, SHA, token="ghs_fixture", transport=read)
    client.verify_target()
    with pytest.raises((ValueError, SandboxGitHubError)):
        observe_review(client, CONFIG_DATA, OBS, issue_number=1, pr_number=2, reviewer_id=reviewer)


def test_failed_transaction_and_stale_writer(tmp_path):
    read = Read()
    client = SandboxGitHub("example", "sandbox", 7, SHA, token="ghs_fixture", transport=read)
    client.verify_target()
    first = observe_review(client, CONFIG_DATA, OBS, issue_number=1, pr_number=2, reviewer_id=14)
    second = {**first, "decision": "dismissed"}
    directory = tmp_path / "state"
    scope = digest({"scope": "test"})
    with open_store(directory) as store:
        assert record(store, scope, 0, first) == (1, False)
        with pytest.raises(ValueError, match="concurrent"):
            record(store, scope, 0, second)
        with pytest.raises(ValueError, match="another selection"):
            revision(store, "foreign")
        with store.transaction() as con:
            con.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON outbox_events BEGIN "
                        "SELECT RAISE(ABORT, 'test'); END")
        with pytest.raises(sqlite3.IntegrityError):
            record(store, scope, 1, second)
    with open_store(directory) as reopened, reopened.transaction() as con:
        assert con.execute("SELECT seq FROM sandbox_review_cursor").fetchone()[0] == 1
        for table in ("sandbox_review_bytes", "artifacts", "audit_records", "outbox_events"):
            assert con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1


def test_store_never_migrates_foreign_database(tmp_path):
    directory = tmp_path / "operator"
    directory.mkdir(mode=0o700)
    db = directory / "mandor-review.sqlite"
    db.write_bytes(b"")
    os.chmod(db, 0o600)
    with pytest.raises(ValueError, match="foreign store"), open_store(directory):
        pytest.fail("unexpected open")
    assert db.read_bytes() == b""


def test_foreign_wal_header_and_orphan_sidecar_are_untouched(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    db = directory / "mandor-review.sqlite"
    foreign = sqlite3.connect(db)
    try:
        assert foreign.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        foreign.execute("CREATE TABLE foreign_data(id INTEGER PRIMARY KEY)")
        foreign.commit()
    finally:
        foreign.close()
    os.chmod(db, 0o600)
    before = db.read_bytes()
    with pytest.raises(ValueError, match="foreign store"), open_store(directory):
        pytest.fail("unexpected foreign database open")
    assert list(directory.iterdir()) == [db] and db.read_bytes() == before
    second = tmp_path / "orphan"
    second.mkdir(mode=0o700)
    stale = second / "mandor-review.sqlite-journal"
    stale.touch(mode=0o600)
    with pytest.raises(ValueError, match="orphaned"), open_store(second):
        pytest.fail("unexpected recovery attempt")
    assert list(second.iterdir()) == [stale] and stale.read_bytes() == b""
