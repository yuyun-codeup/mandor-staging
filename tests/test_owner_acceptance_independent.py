"""Independent acceptance: a real scoped task must precede any billable owner action."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess

import pytest

from mandor.cli import main
from mandor.sandbox_config import CONFIG, WORKFLOW

REPO = "/repos/qa-fixture/sandbox"
RUN = 9
ISSUE = 3
MODEL = "grok-4.20-0309-reasoning"
SOURCE = b"def increment(value):\n    return value + 1\n"


@pytest.fixture
def operator(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir(mode=0o700)
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "init", "-q"], check=True)
    (checkout / "subject.py").write_bytes(SOURCE)
    subprocess.run([*git, "add", "subject.py"], check=True)
    subprocess.run([*git, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "-c",
                    "commit.gpgsign=false", "commit", "-qm", "pin controlled fixture"], check=True)
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    checksum = hashlib.sha256(SOURCE).hexdigest()
    cfg = {"schema": CONFIG, "project_id": "qa-test", "owner": "qa-fixture", "repo": "sandbox",
           "repository_id": 34, "head_sha": revision, "branch": "source", "workflow_id": 201}
    config = tmp_path / "target.json"
    config.write_text(json.dumps(cfg), encoding="utf-8")
    config.chmod(0o600)
    repo = {"id": 34, "full_name": "qa-fixture/sandbox"}
    run_path = f"{REPO}/actions/runs/{RUN}"
    issue_path = f"{REPO}/issues/{ISSUE}"
    responses = {
        REPO: (200, repo), f"{REPO}/git/commits/{revision}": (200, {"sha": revision}),
        run_path: (200, {"id": RUN, "workflow_id": 201, "run_attempt": 1, "repository": repo,
                         "head_repository": repo, "head_sha": revision, "head_branch": "source",
                         "path": WORKFLOW, "event": "workflow_dispatch", "status": "completed",
                         "conclusion": "success"}),
        f"{run_path}/attempts/1/jobs?per_page=100": (200, {"total_count": 1, "jobs": [
            {"id": 414, "run_id": RUN, "head_sha": revision, "name": "Mandor sandbox acceptance",
             "status": "completed", "conclusion": "success", "steps": [
                 {"name": "Check runner arithmetic", "status": "completed", "conclusion": "success"}]}]}),
        issue_path: (200, {"id": 301, "number": ISSUE, "state": "open",
                           "repository_url": "https://api.github.com" + REPO}),
    }
    token = "ghs_fixture_qa204_never_real"
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", token)
    routed = []

    def get(self, path, *, token):
        assert token == "ghs_fixture_qa204_never_real" and path in responses, path
        routed.append(path)
        status, body = responses[path]
        return status, json.dumps(body).encode()

    monkeypatch.setattr("mandor.sandbox_github._DirectHttps.get", get)
    session = tmp_path / "owner"

    def run(step, *args):
        code = main(["owner-test", step, "--session", str(session), *map(str, args)])
        out = capsys.readouterr()
        assert token not in out.out + out.err
        return code, json.loads(out.out or out.err)

    def start(mode):
        rc, _ = run("init", "--target", config, "--checkout", checkout, "--file", "subject.py",
                    "--source-sha256", checksum, "--source-run-id", RUN, "--source-attempt", 1,
                    "--issue", ISSUE, "--provider", "grok", "--model", MODEL,
                    "--execution-mode", mode)
        assert rc == 0 and not routed

    def paid():
        return run("code", "--confirm-sha256", checksum, "--allow-provider", "--share-file",
                   "--accept-cost", "--allow-github-read")

    return start, run, paid, responses, issue_path, routed, session


def test_nonexistent_tracker_never_reaches_paid_adapter(operator):
    start, run, paid, responses, issue_path, routed, session = operator
    start("direct")
    responses[issue_path] = (404, {"message": "not found"})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("http.client.HTTPSConnection", _no_paid_transport)
        rc, _ = run("source-observe", "--allow-github-read")
        assert rc != 0 and issue_path in routed
        assert paid()[0] != 0
    assert not (session / "coding.json").exists()


def test_tracker_identity_rechecked_before_provider_spend(operator, monkeypatch):
    start, run, paid, responses, issue_path, routed, session = operator
    start("direct")
    assert run("source-observe", "--allow-github-read")[0] == 0
    before = routed.count(issue_path)
    responses[issue_path] = (200, {**responses[issue_path][1], "id": 999})
    monkeypatch.setattr("http.client.HTTPSConnection", _no_paid_transport)
    assert paid()[0] != 0
    assert routed.count(issue_path) > before and not (session / "coding.json").exists()


def test_canonical_mode_never_calls_direct_provider(operator, monkeypatch):
    start, run, paid, _, _, _, session = operator
    start("canonical")
    assert run("source-observe", "--allow-github-read")[0] == 0
    monkeypatch.setattr("http.client.HTTPSConnection", _no_paid_transport)
    assert paid()[0] != 0
    assert not (session / "coding.json").exists()


def test_timeout_never_redispatches_paid_run(operator, monkeypatch):
    from test_grok_review import peer

    start, run, paid, _, _, _, session = operator
    start("direct")
    assert run("source-observe", "--allow-github-read")[0] == 0
    # A real HTTP POST reached a local test server, then its response was lost.
    # The request count is captured by that server, not inferred from a fake return value.
    with peer(monkeypatch, outcome="lost") as calls:
        assert paid()[0] != 0
        assert len(calls) == 1
        assert run("recover-code")[0] != 0
        assert paid()[0] != 0 and len(calls) == 1
    assert not (session / "result.txt").exists() and not (session / "coding.json").exists()


def test_scheduler_receipt_import_into_same_owner_session(operator, tmp_path, monkeypatch, capsys):
    from test_grok_review import peer

    start, run, paid, _, _, _, session = operator
    start("canonical")
    assert run("source-observe", "--allow-github-read")[0] == 0
    run_key = run("status")[1]["coding_run_key"]
    project = "qa-test"
    root = tmp_path / "canonical-state"
    root.mkdir(mode=0o700)
    private = tmp_path / "enrollment"
    private.mkdir(mode=0o700)
    registry, account = private / "plugins.sqlite", private / "account.json"
    repo = tmp_path / "checkout"
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    def cli(*args):
        code = main([str(x) for x in args])
        out = capsys.readouterr()
        assert code == 0, (args[0:2], out.err)
        return json.loads(out.out)

    reg = ["plugins", "--db", registry, "--project", project]
    cli(*reg, "install", "grok", "--ref", "mode_ref=policy://operator/consent")
    cli(*reg, "enable", "grok", "--expected", 1)
    cli(*reg, "pin", "grok", "--run", run_key)
    scope = ["--project", project, "--provider", "grok", "--account-file", account]
    with peer(monkeypatch) as calls:
        cli("owner-task", "bind-credential", *scope)
        rc, _ = run("canonical-enqueue", "--state-dir", root, "--registry", registry,
                    "--account-file", account, "--plugin-revision", 2)
        assert rc == 0 and not calls
        execute = ["--allow-github-read", "--confirm-sha256", hashlib.sha256(SOURCE).hexdigest(),
                   "--allow-provider", "--share-file", "--accept-cost"]
        rc, completed = run("canonical-execute", *execute)
        assert rc == 0 and completed["attempt_state"] == "succeeded"
        rc, registry_proof = run("registry", "--registry", registry)
        assert rc == 0 and registry_proof["state"] == "registry_admission_bound_to_native_receipt"
        assert run("canonical-execute", *execute)[0] == 0 and len(calls) == 1
        state = cli("owner-task", "status", "--state-dir", root, "--project", project, "--run", run_key)
        assert state["attempt_state"] == "succeeded" and state["task_state"] == "review"
        assert state["gate_state"] == "waiting" and len(calls) == 1
        rc, proof = run("import-canonical", "--state-dir", root)
        assert rc == 0 and proof["run_id"] == run_key and proof["receipt_sha256"] == state["receipt_sha256"]
        assert proof["artifact_sha256"] == hashlib.sha256((session / "result.txt").read_bytes()).hexdigest()
        assert run("archive", "--confirm-artifact", proof["artifact_sha256"])[0] == 0
        backup, restored = tmp_path / "backup", tmp_path / "restored"
        pins = ["--project", project, "--run", run_key, "--commit", head,
                "--artifact-sha256", proof["artifact_sha256"]]
        archived = cli("owner-backup", "snapshot", *pins, "--state-dir", root, "--output", backup)
        manifest = archived["manifest_sha256"]
        verified = cli("owner-backup", "restore", *pins, "--archive", backup, "--output", restored,
                       "--manifest-sha256", manifest)
        assert archived["graph_sha256"] == verified["graph_sha256"] and verified["fresh_reopen_verified"]
        restore_args = ["--archive", backup, "--manifest-sha256", manifest,
                        "--confirm-artifact", proof["artifact_sha256"]]
        # A complete original ledger must not be misrepresented as a restored copy.
        assert run("verify-restored", "--restored", root, *restore_args)[0] != 0
        rc, result = run("verify-restored", "--restored", restored, *restore_args)
        assert rc == 0 and result["state"] == "fresh_disposable_restore_read_back"
        assert result["staging_rehearsal_proven"] is False
        if "MANDOR_QA_BUILT_DESK" in os.environ:
            # Only the installed-wheel harness supplies actual compiled assets and a throwaway
            # path. It consumes the resulting snapshot in a real browser after pytest exits.
            rc, desk = run("canonical-desk", "--state-dir", root,
                           "--output", os.environ["MANDOR_QA_SEALED_DESK"],
                           "--assets", os.environ["MANDOR_QA_BUILT_DESK"])
            assert rc == 0 and desk["state"] == "sealed_canonical_graph_read_back"
            assert desk["browser_launched"] is False
        assert paid()[0] != 0 and len(calls) == 1
    status = run("status")[1]
    assert status["steps"]["canonical_scheduler"] == "canonical_task_run_attempt_observed_at_import"
    assert status["steps"]["local_cas"] == "local_bytes_verified_at_archive"
    assert status["publish_authorized"] is False and status["release_authorized"] is False


@pytest.mark.parametrize("order", ["import_first", "enqueue_first"])
def test_prior_canonical_receipt_cannot_authorize_new_route(operator, tmp_path, monkeypatch, capsys, order):
    """Two genuinely distinct private registries must not turn one review into a second charge."""
    from test_grok_review import peer

    start, run, _, _, _, _, session = operator
    start("canonical")
    assert run("source-observe", "--allow-github-read")[0] == 0
    project, key = "qa-test", run("status")[1]["coding_run_key"]
    repo = tmp_path / "checkout"
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    checksum = hashlib.sha256(SOURCE).hexdigest()
    selections = []

    def cli(*args):
        code = main([str(x) for x in args])
        captured = capsys.readouterr()
        assert code == 0, captured.err
        return json.loads(captured.out)

    with peer(monkeypatch) as wire:
        for suffix in ("external", "session"):
            parent = tmp_path / suffix
            parent.mkdir(mode=0o700)
            state = parent / "state"
            state.mkdir(mode=0o700)
            registry, account = parent / "registry.sqlite", parent / "account.json"
            reg = ["plugins", "--db", registry, "--project", project]
            cli(*reg, "install", "grok", "--ref", "mode_ref=policy://operator/consent")
            cli(*reg, "enable", "grok", "--expected", 1)
            cli(*reg, "pin", "grok", "--run", key)
            cli("owner-task", "bind-credential", "--project", project, "--provider", "grok",
                "--account-file", account)
            selections.append(["--state-dir", state, "--registry", registry, "--account-file", account,
                               "--plugin-revision", 2])
        external, selected = selections
        external_task = [*external, "--project", project, "--run", key, "--provider", "grok",
                         "--model", MODEL, "--checkout", repo, "--commit", head, "--file", "subject.py",
                         "--sha256", checksum]
        if order == "enqueue_first":
            assert run("canonical-enqueue", *selected)[0] == 0
        cli("owner-task", "enqueue", *external_task)
        cli("owner-task", "execute", *external_task, "--allow-provider", "--share-file", "--accept-cost")
        assert len(wire) == 1
        imported, _ = run("import-canonical", "--state-dir", external[1])
        if order == "enqueue_first":
            assert imported != 0
            assert not (session / "coding.json").exists()
            assert cli("owner-task", "status", "--project", project, "--run", key,
                       "--state-dir", selected[1])["attempt_state"] == "pending"
        else:
            assert imported == 0
            # Submitting a fresh selection after accepting historical work cannot buy another result.
            run("canonical-enqueue", *selected)
            run("canonical-execute", "--allow-github-read", "--confirm-sha256", checksum,
                "--allow-provider", "--share-file", "--accept-cost")
        assert len(wire) == 1


def _no_paid_transport(*args, **kwargs):
    raise AssertionError("unexpected provider connection in a denied operation")
