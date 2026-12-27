"""Use real bundled adapters and their existing controlled boundary fixtures from the owner CLI."""

import hashlib
import json
import subprocess
import sys
from contextlib import contextmanager

import pytest

from mandor import cli, owner_task


@contextmanager
def provider_boundary(provider, tmp_path, monkeypatch):
    if provider == "grok":
        from test_grok_review import MODEL, peer

        with peer(monkeypatch) as calls:
            yield MODEL, (), calls
        return
    from test_claude_owner import PROGRAM

    from mandor import claude_cli

    binary = tmp_path / "claude"
    binary.write_text(f"#!{sys.executable}\n" + PROGRAM)
    binary.chmod(0o500)
    raw = binary.read_bytes()
    monkeypatch.setattr(
        claude_cli,
        "PINS",
        {
            (claude_cli.platform.system(), claude_cli.platform.machine()): (
                len(raw),
                hashlib.sha256(raw).hexdigest(),
            ),
        },
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-owner-test-only-fake")
    call = claude_cli._call
    calls = []

    def count(binary, argv, *args, **kwargs):
        if "--print" in argv:
            calls.append(1)
        return call(binary, argv, *args, **kwargs)

    monkeypatch.setattr(claude_cli, "_call", count)
    yield "haiku", ("--binary", str(binary)), calls


@pytest.mark.parametrize(("provider", "plugin"), [("claude", "claude-code"), ("grok", "grok")])
@pytest.mark.parametrize("expire_before_send", [False, True])
def test_native_owner_graph_multiple_providers(
    provider, plugin, tmp_path, monkeypatch, capsys, expire_before_send
):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    repo = tmp_path / "source"
    repo.mkdir()
    data = b"def twice(x): return x + x\n"
    (repo / "maths.py").write_bytes(data)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "add", "maths.py"], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=QA",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "test",
        ],
        check=True,
    )
    rev = subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip()
    project, run = "p1", "uat-one"
    registry = tmp_path / "plugins.sqlite"
    reg = ["plugins", "--project", project, "--db", str(registry)]
    for command in (
        ["install", plugin, "--ref", "mode_ref=policy://operator/consent"],
        ["enable", plugin, "--expected", "1"],
        ["pin", plugin, "--run", run],
    ):
        assert cli.main([*reg, *command]) == 0
    with provider_boundary(provider, tmp_path, monkeypatch) as (model, native, calls):
        acct = tmp_path / "account-private.json"
        assert (
            cli.main(
                [
                    "owner-task",
                    "bind-credential",
                    "--project",
                    project,
                    "--provider",
                    provider,
                    "--account-file",
                    str(acct),
                ]
            )
            == 0
        )
        selected = [
            "--project",
            project,
            "--run",
            run,
            "--provider",
            provider,
            "--account-file",
            str(acct),
            "--registry",
            str(registry),
            "--plugin-revision",
            "2",
            "--model",
            model,
            "--checkout",
            str(repo),
            "--commit",
            rev,
            "--file",
            "maths.py",
            "--sha256",
            hashlib.sha256(data).hexdigest(),
            "--state-dir",
            str(state),
        ]
        assert cli.main(["owner-task", "enqueue", *selected]) == 0
        assert not calls
        capsys.readouterr()
        if expire_before_send:
            from mandor.plugins import PluginRegistry

            admit = PluginRegistry.admit_live

            def expire_after_admission(registry, *a, **kw):
                result = admit(registry, *a, **kw)
                with (
                    owner_task._store(state, write=True) as store,
                    store.transaction(immediate=True) as db,
                ):
                    db.execute("UPDATE leases SET expires_at='2000-01-01T00:00:00Z'")
                return result

            monkeypatch.setattr(PluginRegistry, "admit_live", expire_after_admission)
            assert (
                cli.main(
                    [
                        "owner-task",
                        "execute",
                        *selected,
                        *native,
                        "--allow-provider",
                        "--share-file",
                        "--accept-cost",
                    ]
                )
                != 0
            )
            assert not calls
            assert owner_task.read_status(state, project, run)["recovery"] == "unknown_observe_only"
            return
        for _ in range(2):
            assert (
                cli.main(
                    [
                        "owner-task",
                        "execute",
                        *selected,
                        *native,
                        "--allow-provider",
                        "--share-file",
                        "--accept-cost",
                    ]
                )
                == 0
            )
            out = json.loads(capsys.readouterr().out)
            assert out["attempt_state"] == "succeeded" and out["gate_state"] == "waiting"
            assert out["provider"] == provider and out["decision"] == "HOLD"
        assert len(calls) == 1
        receipt, artifact = owner_task.export_review(state, project, run)
        assert (
            receipt["artifact_sha256"]
            == hashlib.sha256(artifact).hexdigest()
            == out["artifact_sha256"]
        )
        assert not (out["release_authorized"] or out["publish_authorized"])
