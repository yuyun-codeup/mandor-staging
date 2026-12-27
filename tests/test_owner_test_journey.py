"""The real entry points, a disposable Git repo/CAS/outbox, and controlled provider peers."""

import base64
import copy
import hashlib
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from mandor.cli import main
from mandor.sandbox_config import CONFIG


@contextmanager
def controlled_coding(provider, root, monkeypatch, fault=False):
    """Only replace actual vendor boundary; exercise the real CLI, reservation and export."""
    if provider == "grok":
        from test_grok_review import peer

        with peer(monkeypatch, "lost" if fault else "ok") as calls:
            yield calls, []
        return
    calls = []
    if provider == "codex":
        from mandor import codex_cli

        orig = codex_cli._live

        def transport(native, model, token, deadline):
            calls.append(model)
            return b"controlled native response"

        def native(archive, prompt, model, one):
            assert "def twice(x):" in prompt and one({"model": model}, model, 100)
            return "Verify that doubling zero returns zero."

        def one(args, content):
            return orig(args, content, execute=native, request=transport)

        monkeypatch.setattr(codex_cli, "_live", one)
        monkeypatch.setenv("MANDOR_CODEX_API_KEY", "owner-fixture-not-real")
        yield calls, ["--tool", root / "fixture-codex.tar.gz"]
        return
    from test_claude_owner import PROGRAM

    from mandor import claude_cli

    executable = root / "claude"
    executable.write_text(f"#!{sys.executable}\n{PROGRAM}")
    executable.chmod(0o500)
    raw = executable.read_bytes()
    monkeypatch.setattr(
        claude_cli,
        "PINS",
        {
            (claude_cli.platform.system(), claude_cli.platform.machine()): (
                len(raw),
                hashlib.sha256(raw).hexdigest(),
            )
        },
    )
    real = claude_cli._call

    def cli(binary, argv, *args, **kwargs):
        if "--print" in argv:
            calls.append("haiku")
        return real(binary, argv, *args, **kwargs)

    monkeypatch.setattr(claude_cli, "_call", cli)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fixture-owner-not-real")
    yield calls, ["--tool", executable]


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("codex", "gpt-5.4"),
        ("claude", "haiku"),
        ("grok", "grok-4.20-0309-reasoning"),
        ("grok_lost", "grok-4.20-0309-reasoning"),
    ],
)
def test_complete_journey_same_bytes_not_same_head(tmp_path, monkeypatch, capsys, provider, model):
    TEXT = b"def twice(x): return x + x\n"
    from test_sandbox_draft import API, BASE, BLOB, HEAD, HTREE, ROOT

    fault = provider == "grok_lost"
    if fault:
        provider = "grok"

    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "scope.py").write_bytes(TEXT)
    subprocess.run([*git, "add", "scope.py"], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "scope",
        ],
        check=True,
    )
    src = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    assert src != HEAD
    sha = hashlib.sha256(TEXT).hexdigest()
    target = {
        "schema": CONFIG,
        "project_id": "lab",
        "owner": "example",
        "repo": "sandbox",
        "repository_id": 8,
        "head_sha": src,
        "branch": "source",
        "workflow_id": 12,
    }
    cf = tmp_path / "source.json"
    cf.write_text(json.dumps(target))
    cf2 = tmp_path / "candidate.json"
    cf2.write_text(json.dumps({**target, "head_sha": HEAD, "branch": "pilot"}))
    session = tmp_path / "session"

    def run(step, *add, code=0):
        result = main(["owner-test", step, "--session", str(session), *(str(x) for x in add)])
        streams = capsys.readouterr()
        assert result == code, (step, streams)
        return json.loads(streams.out or streams.err)

    api = API()
    routes = api.routes
    source_run = copy.deepcopy(routes[f"{ROOT}/actions/runs/45"])
    source_run.update({"id": 44, "head_sha": src, "head_branch": "source"})
    jobs = copy.deepcopy(routes[f"{ROOT}/actions/runs/45/attempts/1/jobs?per_page=100"])
    jobs["jobs"][0].update({"id": 672, "run_id": 44, "head_sha": src})
    routes[f"{ROOT}/git/commits/{src}"] = {"sha": src}
    routes[f"{ROOT}/actions/runs/44"] = source_run
    routes[f"{ROOT}/actions/runs/44/attempts/1/jobs?per_page=100"] = jobs
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "ghs_fixture")
    monkeypatch.setattr(
        "mandor.sandbox_github._DirectHttps.get", lambda self, path, *, token: api.get(path, token)
    )
    run(
        "init",
        "--target",
        cf,
        "--checkout",
        repo,
        "--file",
        "scope.py",
        "--source-sha256",
        sha,
        "--source-run-id",
        44,
        "--source-attempt",
        1,
        "--issue",
        8,
        "--model",
        model,
        "--provider",
        provider,
    )
    run("import-canonical", "--state-dir", session, code=2)
    assert not api.calls
    run("code", "--confirm-sha256", sha, code=2)
    routes[f"{ROOT}/issues/8"] = {
        "number": 8,
        "id": 850,
        "state": "open",
        "repository_url": "https://api.github.com" + ROOT,
    }
    route = routes[f"{ROOT}/issues/8"]
    route["pull_request"] = {"url": "not_an_issue"}
    run("source-observe", "--allow-github-read", code=2)
    assert not (session / "issue.json").exists()
    del route["pull_request"]
    run("source-observe", "--allow-github-read")
    with controlled_coding(provider, tmp_path, monkeypatch, fault) as (calls, tool):
        run("code", "--confirm-sha256", sha, code=2)
        assert not calls
        route["id"] = 910
        run(
            "code",
            "--allow-github-read",
            "--confirm-sha256",
            sha,
            *tool,
            "--allow-provider",
            "--share-file",
            "--accept-cost",
            code=2,
        )
        assert not calls
        route["id"] = 850
        if fault:
            flags = [
                "--confirm-sha256",
                sha,
                "--allow-github-read",
                "--allow-provider",
                "--share-file",
                "--accept-cost",
            ]
            assert run("code", *flags, code=2)["state"] == "unknown"
            assert run("status")["next"]["step"] == "recover-code"
            assert run("code", *flags, code=2)["state"] == "unknown"
            run("recover-code", code=2)
            assert len(calls) == 1 and not (session / "result.txt").exists()
            return
        got = run(
            "code",
            "--confirm-sha256",
            sha,
            "--allow-github-read",
            *tool,
            "--allow-provider",
            "--share-file",
            "--accept-cost",
        )
        assert got["state"] == "review_pending"
        run("recover-code")
        assert len(calls) == 1
    data = (session / "result.txt").read_bytes()
    artifact = hashlib.sha256(data).hexdigest()
    run("archive", "--confirm-artifact", "0" * 64, code=2)
    run("archive", "--confirm-artifact", artifact)
    if provider == "codex":
        # A real local registry + actual ordered Specify checkpoint for these artifact bytes.
        registry = tmp_path / "plugins.sqlite"
        for operation in (["install", "specify"], ["enable", "specify", "--expected", "1"]):
            assert main(["plugins", "--db", str(registry), "--project", "lab", *operation]) == 0
            capsys.readouterr()
        workflow = tmp_path / "flow.yml"
        workflow.write_bytes((Path(__file__).parent / "fixtures/specify/workflow.yml").read_bytes())
        workflow.chmod(0o600)
        ledger = tmp_path / "specify-ledger"
        ledger.mkdir(mode=0o700)
        witness = run(
            "specify-record",
            "--registry",
            registry,
            "--ledger",
            ledger,
            "--workflow",
            workflow,
            "--workflow-sha256",
            hashlib.sha256(workflow.read_bytes()).hexdigest(),
            "--confirm-artifact",
            artifact,
            "--phase",
            "specify",
        )
        assert (
            witness["artifact_sha256"] == artifact
            and witness["steps_executed"] == witness["gates_approved"] == 0
        )
    args = [
        "--target",
        cf2,
        "--base-sha",
        BASE,
        "--base-branch",
        "main",
        "--run-id",
        45,
        "--attempt",
        1,
        "--reviewer-id",
        14,
        "--confirm-artifact",
        artifact,
    ]
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({**target, "project_id": "other"}))
    run("freeze", "--target", wrong, *args[2:], code=2)
    import mandor.owner_test.session as binding

    original = binding.write_new_json

    def pause(path, payload):
        if path.name == "candidate-target.json":
            raise OSError("interrupted")
        original(path, payload)

    with monkeypatch.context() as m:
        m.setattr(binding, "write_new_json", pause)
        run("freeze", *args, code=2)
    # First full commitment survived; mismatch cannot replace it. Same pins can finish.
    bad = list(args)
    bad[bad.index("--reviewer-id") + 1] = 21
    run("freeze", *bad, code=2)
    run("freeze", *args)
    run("candidate-observe", "--allow-github-read")
    if provider == "codex":
        from datetime import UTC, datetime

        from test_sandbox_webhook import KEY, package, payload

        from mandor.sandbox_webhook import HookVerifier, receive

        obj = payload(datetime.now(UTC))
        provider_repo = {"id": 8, "full_name": "example/sandbox"}
        obj.update({"repository": provider_repo})
        obj["workflow"].update(id=12)
        obj["workflow_run"].update(
            id=45,
            workflow_id=12,
            repository=provider_repo,
            head_repository=provider_repo,
            head_sha=HEAD,
            head_branch="pilot",
        )
        raw, headers = package(obj)
        wake = tmp_path / "wake"
        receive(
            json.loads(cf2.read_text()),
            45,
            1,
            wake,
            "operator_capture",
            raw,
            headers,
            HookVerifier(KEY),
        )
        wakeproof = run("webhook-reconcile", "--allow-github-read", "--store-dir", wake)
        assert (
            wakeproof["provenance"] == "operator_capture"
            and not wakeproof["internet_origin_verified"]
        )
    run("draft-prepare", "--allow-github-read", "--confirm-artifact", artifact, code=2)
    assert not (session / "proposal.json").exists()
    # The human prepares one new candidate commit containing the reviewed output EXACTLY;
    # the fixture updates the remote peer only. Mandor never writes to GitHub.
    routes[f"{ROOT}/git/trees/{HTREE}?recursive=1"]["tree"][0]["size"] = len(data)
    routes[f"{ROOT}/git/blobs/{BLOB}"].update(
        {"size": len(data), "content": base64.b64encode(data).decode()}
    )
    proposal = run("draft-prepare", "--allow-github-read", "--confirm-artifact", artifact)
    assert proposal["draft_created"] is False
    run("draft-verify", "--allow-github-read", "--pr", 17)
    pr = routes[f"{ROOT}/pulls/17"]
    pr["user"] = {"id": 13}
    routes[f"{ROOT}/issues/8"] = {
        "number": 8,
        "id": 850,
        "state": "open",
        "repository_url": "https://api.github.com" + ROOT,
    }
    run("review", "--allow-github-read", code=2)  # Cannot treat draft as reviewed.
    pr["draft"] = False
    rows = [
        {
            "id": 705,
            "user": {"id": 15, "type": "User"},
            "state": "APPROVED",
            "submitted_at": "2026-01-01T00:00:02Z",
            "commit_id": HEAD,
            "pull_request_url": "https://api.github.com" + ROOT + "/pulls/17",
        }
    ]
    routes[f"{ROOT}/pulls/17/reviews?per_page=100"] = rows
    assert run("review", "--allow-github-read")["state"] == "no_review"
    rows[0]["user"]["id"] = 14
    r = run("review", "--allow-github-read")
    assert r["state"] == "approval_observed"
    run("notify", "--confirm-event", "other", code=2)
    assert run("notify", "--confirm-event", r["event_id"])["state"] == "local_maildir_delivered"
    summary = run("status")
    assert summary["artifact_sha256"] == artifact
    assert (
        summary["steps"]["source_actions"]
        == summary["steps"]["candidate_actions"]
        == "provider_observation_succeeded"
    )
    assert summary["steps"]["github_review"] == "approval_observed"
    assert summary["steps"]["local_notification"] == "local_maildir_no_external_delivery"
    assert (
        summary["steps"]["s3"] == "not_run" and summary["steps"]["canonical_scheduler"] == "not_run"
    )
    assert not summary["release_authorized"] and not summary["publish_authorized"]
    # Local record drift must never keep a green aggregate.
    (session / "result.txt").write_bytes(b"replaced")
    run("status", code=2)


def test_foreign_or_symlink_session_never_contacts_provider(tmp_path):
    from mandor.owner_test.session import private_dir

    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        private_dir(alias)
    with pytest.raises(ValueError):
        private_dir(Path("relative"))
