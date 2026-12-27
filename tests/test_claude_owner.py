"""Exercise a controlled executable through the operator CLI; never contact a paid service."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mandor import claude_cli, cli

PROGRAM = '''
import hashlib, json, os, sys, time
flags = sys.argv[1:]
if flags == ["--version"]:
    assert "ANTHROPIC_API_KEY" not in os.environ
    print("2.1.358 (Claude Code)")
elif flags == ["--help"]:
    assert "ANTHROPIC_API_KEY" not in os.environ
    print("--bare --restricted --tools --strict-mcp-config --disallowedTools "
          "--no-session-persistence --max-budget-usd --output-format --permission-mode")
else:
    for mandatory in ("--bare", "--restricted", "--print", "--no-session-persistence",
                      "--no-chrome", "--disable-slash-commands", "--strict-mcp-config"):
        assert mandatory in flags
    for flag, value in {"--tools":"", "--disallowedTools":"mcp__*", "--max-turns":"1",
                        "--permission-mode":"dontAsk", "--model":"haiku",
                        "--mcp-config":'{"mcpServers":{}}', "--max-budget-usd":"0.10"}.items():
        assert flags[flags.index(flag)+1] == value
    assert os.listdir() == [] and "TEST_UPSTREAM_SECRET" not in os.environ
    assert "ANTHROPIC_BASE_URL" not in os.environ and "GITHUB_TOKEN" not in os.environ
    assert os.environ["ANTHROPIC_API_KEY"].startswith("sk-ant-")
    source = sys.stdin.buffer.read()
    assert source.endswith(b"def twice(x): return x + x\\n")
    print(json.dumps({"type":"result", "subtype":"success", "is_error": False, "num_turns":1,
                      "result":"def test_twice():\\n    assert twice(2) == 4\\n"}))
'''


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    executable = tmp_path / "claude"
    executable.write_text(f"#!{sys.executable}\n{PROGRAM}")
    executable.chmod(0o500)
    raw = executable.read_bytes()
    # No runtime knob can add or replace official digests; test injection only.
    monkeypatch.setattr(claude_cli, "PINS", {
        (claude_cli.platform.system(), claude_cli.platform.machine()): (len(raw), hashlib.sha256(raw).hexdigest())
    })
    source = b"def twice(x): return x + x\n"
    repo = tmp_path / "sandbox-checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "maths.py").write_bytes(source)
    subprocess.run(["git", "-C", str(repo), "add", "maths.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=QA", "-c",
                    "user.email=qa@example.invalid", "-c", "commit.gpgsign=false", "commit",
                    "-qm", "reviewed source fixture"], check=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip()
    # A dirty checkout must never substitute working-tree bytes for the reviewed Git blob.
    (repo / "maths.py").write_text("do not transmit these different working-tree bytes\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-owner-test-only-fake")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("TEST_UPSTREAM_SECRET", "do-not-copy")
    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    pins = ["--project", "project-a", "--run-key", "run-a", "--file", "maths.py",
            "--head", head, "--source-sha256", hashlib.sha256(source).hexdigest(),
            "--state-dir", str(state)]
    common = ["--binary", str(executable), "--repo", str(repo), *pins]
    flags = ["--allow-provider", "--share-file", "--accept-estimated-cost"]
    return executable, state, pins, common, flags


def test_checked_user_entrypoint_prepare_run_and_reopen(sandbox, capsys):
    exe, state, pins, common, flags = sandbox
    assert cli.main(["claude", "doctor", "--binary", str(exe)]) == 0
    assert json.loads(capsys.readouterr().out)["provider_called"] is False
    assert cli.main(["claude", "prepare", *common]) == 0
    prepared = json.loads(capsys.readouterr().out)
    assert prepared["source_bytes"] == 27 and not prepared["provider_called"]
    assert not list(state.iterdir())
    assert cli.main(["claude", "run", *common, *flags]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "succeeded" and result["review_pending"]
    assert result["release_authorized"] is result["publish_authorized"] is False
    assert "test_twice" not in json.dumps(result)
    path = next(state.iterdir())
    proposal = path / "proposal.txt"
    assert "test_twice" in proposal.read_text() and proposal.stat().st_mode & 0o077 == 0
    assert hashlib.sha256(proposal.read_bytes()).hexdigest() == result["artifact_sha256"]
    assert cli.main(["claude", "status", *pins]) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert cli.main(["claude", "run", *common, *flags]) == 0
    assert json.loads(capsys.readouterr().out) == result
    proposal.write_text("changed")
    assert cli.main(["claude", "status", *pins]) == 1
    assert "artifact_drift" in capsys.readouterr().err


def test_consent_and_credentials_required_before_attempt(sandbox, monkeypatch, capsys):
    _, state, _, common, flags = sandbox
    for withheld in flags:
        assert cli.main(["claude", "run", *common, *(f for f in flags if f != withheld)]) == 1
        assert "consent_required" in capsys.readouterr().err
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert cli.main(["claude", "run", *common, *flags]) == 1
    assert not list(state.iterdir()) and "api_key_required" in capsys.readouterr().err


def test_unknown_attempt_is_not_automatically_redispatched(sandbox, monkeypatch, capsys):
    _, _, pins, common, flags = sandbox
    call = claude_cli._call
    paid = []

    def changed(binary, argv, *args, **kwargs):
        if "--print" in argv:
            paid.append(1)
            return b'{"result": "private-provider-error"}'
        return call(binary, argv, *args, **kwargs)

    monkeypatch.setattr(claude_cli, "_call", changed)
    for _ in range(2):
        assert cli.main(["claude", "run", *common, *flags]) == 3
        assert json.loads(capsys.readouterr().out)["state"] == "unknown"
    assert cli.main(["claude", "status", *pins]) == 3
    assert paid == [1]


def test_output_and_time_bounds(tmp_path):
    env = {"PATH": os.defpath}
    for args, seconds, cap in ((["-c","print('x'*30)"], 2, 5), (["-c","import time;time.sleep(3)"], 1, 50)):
        with pytest.raises(claude_cli.ClaudeError):
            claude_cli._call(Path(sys.executable), args, tmp_path, env, b"", seconds=seconds, limit=cap)


def test_digest_and_symlink_checks(sandbox, tmp_path):
    exe, _, _, _, _ = sandbox
    exe.chmod(0o700)
    exe.write_bytes(exe.read_bytes().replace(b"test_twice", b"test_other"))
    with pytest.raises(claude_cli.ClaudeError, match="wrong_binary"):
        claude_cli._copy_release(exe, tmp_path / "bad")
    link = tmp_path / "link"
    link.symlink_to(exe)
    with pytest.raises(OSError):
        claude_cli._copy_release(link, tmp_path / "bad2")

@pytest.mark.parametrize("body", ["status only", "pass", "def test_empty(): pass", "ghp_fake-token"])
def test_prose_or_secret_is_not_a_successful_test_artifact(body):
    payload = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                          "num_turns": 1, "result": body}).encode()
    with pytest.raises(claude_cli.ClaudeError):
        claude_cli._proposal(payload)

@pytest.mark.parametrize("fail_on", [1, 2])
def test_reservation_directory_sync_fails_before_any_paid_call(sandbox, monkeypatch, fail_on):
    _, state, _, common, flags = sandbox
    synced = []
    original = claude_cli._call

    def sync(path):
        synced.append(path)
        if len(synced) == fail_on:
            raise OSError("durability unavailable")

    def call(binary, argv, *args, **kw):
        assert "--print" not in argv, "a non-durable reservation must not incur cost"
        return original(binary, argv, *args, **kw)

    monkeypatch.setattr(claude_cli, "_sync_directory", sync)
    monkeypatch.setattr(claude_cli, "_call", call)
    assert cli.main(["claude", "run", *common, *flags]) == 1
    assert len(synced) == fail_on
    assert (next(state.iterdir()) / "reservation.json").exists()
    assert cli.main(["claude", "run", *common, *flags]) == 3


def test_wrong_commit_or_source_digest_cannot_reach_provider(sandbox, capsys):
    _, state, _, common, flags = sandbox
    for label, bad in (("--head", "1" * 40), ("--source-sha256", "1" * 64)):
        wrong = common.copy()
        wrong[wrong.index(label) + 1] = bad
        assert cli.main(["claude", "run", *wrong, *flags]) == 1
        assert not list(state.iterdir())
        assert "working-tree bytes" not in capsys.readouterr().err


@pytest.mark.parametrize("marker", [
    "Bearer owner-fixture-secret", "xoxb-fake-block-this-value", "xai-fixture-api-value",
    "sk-test-fixture-private", "AKIAABCDEFGHIJKLMNOP", "API_KEY='privatecredential'",
    "sk-ant-owner-test-only-fake",
])
def test_credential_echo_is_not_persisted(sandbox,monkeypatch,capsys,marker):
    _,state,pins,common,flags=sandbox
    real_call=claude_cli._call
    def called(binary,argv,*args,**kwargs):
        if "--print" not in argv:
            return real_call(binary,argv,*args,**kwargs)
        body="def test_example():\n    assert True  # " + marker
        return json.dumps({"type":"result","subtype":"success","num_turns":1,"is_error":False,"result":body}).encode()
    monkeypatch.setattr(claude_cli,"_call",called)
    assert cli.main(["claude","run",*common,*flags])==3
    result=capsys.readouterr()
    assert marker not in result.out and marker not in result.err
    stored=next(state.iterdir())
    assert not (stored/"proposal.txt").exists()
    assert marker not in (stored/"receipt.json").read_text()
    assert cli.main(["claude","status",*pins])==3


def test_pinned_claude_plugin_creates_one_proposal_and_reopens(sandbox, capsys):
    exe, state, pins, common, flags = sandbox
    fields = dict(zip(common[::2], common[1::2], strict=True))
    prefix = ["plugins", "--db", str(state / "plugins.db"), "--project", fields["--project"]]

    def invoke(args, code=0):
        assert cli.main([*prefix, *args]) == code
        captured = capsys.readouterr()
        return json.loads(captured.out) if captured.out else captured.err

    invoke(["install", "claude-code", "--ref", "mode_ref=policy://operator/consent"])
    invoke(["enable", "claude-code", "--expected", "1"])
    invoke(["pin", "claude-code", "--run", fields["--run-key"]])
    params = ["invoke", "claude-code", "--run", fields["--run-key"], "--revision", "2",
              "--binary", str(exe), "--state-dir", str(state), "--repo", fields["--repo"],
              "--head", fields["--head"], "--file", fields["--file"],
              "--source-sha256", fields["--source-sha256"]]
    assert "source_provider_cost_consents_required" in invoke(params, 1)
    result = invoke([*params, *flags])
    assert result["admission"]["capability"] == "propose_test"
    assert result["receipt"]["state"] == "succeeded" and result["receipt"]["review_pending"] is True
    assert invoke([*params, *flags])["admission"]["reused"]
    directories = list(state.glob("claude-*/proposal.txt"))
    assert len(directories) == 1
    assert hashlib.sha256(directories[0].read_bytes()).hexdigest() == result["receipt"]["artifact_sha256"]
    invoke(["disable", "claude-code", "--expected", "2"])
    assert "not_enabled" in invoke([*params, *flags], 1)
