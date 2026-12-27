"""Operator CLI + canonical store + actual registry/native adapter; only transport is controlled."""

import hashlib
import json
import subprocess

import pytest

from mandor import cli, codex_cli, codex_runtime, owner_task


@pytest.fixture
def workflow(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "reviewed"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    body = b"def plus_one(value):\n    return value+1\n"
    (repo / "number.py").write_bytes(body)
    subprocess.run(["git", "-C", str(repo), "add", "number.py"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=QA",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "approved file",
        ],
        check=True,
    )
    rev = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    state = private / "state"
    state.mkdir(mode=0o700)
    project, run = "test-project", "solo-review"
    reg = private / "plugins.sqlite"
    account = private / "account.json"
    args = [
        "--project",
        project,
        "--run",
        run,
        "--provider",
        "codex",
        "--model",
        "gpt-5.4",
        "--registry",
        str(reg),
        "--plugin-revision",
        "2",
        "--account-file",
        str(account),
        "--checkout",
        str(repo),
        "--commit",
        rev,
        "--file",
        "number.py",
        "--sha256",
        hashlib.sha256(body).hexdigest(),
        "--state-dir",
        str(state),
    ]
    pl = ["plugins", "--db", str(reg), "--project", project]
    for cmd in (
        ["install", "codex-cli", "--ref", "mode_ref=policy://operator/consent"],
        ["enable", "codex-cli", "--expected", "1"],
        ["pin", "codex-cli", "--run", run],
    ):
        assert cli.main([*pl, *cmd]) == 0, capsys.readouterr().err
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", "offline-owner-test-key-one")
    assert (
        cli.main(
            [
                "owner-task",
                "bind-credential",
                "--project",
                project,
                "--provider",
                "codex",
                "--account-file",
                str(account),
            ]
        )
        == 0
    )
    assert "offline-owner-test-key-one" not in account.read_text()
    monkeypatch.delenv("MANDOR_CODEX_API_KEY")
    assert cli.main(["owner-task", "enqueue", *args]) == 0, capsys.readouterr().err
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", "offline-owner-test-key-one")
    calls = []

    def send(native, model, token, deadline):
        assert (
            token == "offline-owner-test-key-one"
            and body.decode() in native["input"][-1]["content"][0]["text"]
        )
        calls.append(model)
        event = {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "model": model,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Add a zero-input test."}],
                    }
                ],
            },
        }
        return b"data: " + json.dumps(event).encode() + b"\n\n"

    def controlled(_archive, prompt, model, one):
        native = {
            "model": model,
            "instructions": "Controlled transport, production parser.",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
        }
        pin = hashlib.sha256(
            json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        msg = codex_runtime.native_request({"native": native, "native_sha256": pin}, prompt, model)
        return codex_runtime.verify_stream(one(msg, model, 100), model)

    live = codex_cli._live
    monkeypatch.setattr(
        codex_cli, "_live", lambda a, b: live(a, b, execute=controlled, request=send)
    )
    capsys.readouterr()
    flags = [
        "--archive",
        str(private / "unused-release.tar.gz"),
        "--allow-provider",
        "--share-file",
        "--accept-cost",
    ]
    return state, project, run, args, flags, pl, calls


def test_cli_provider_once_wrong_cred_and_changed_replay(workflow, monkeypatch, capsys):
    state, project, run, args, flags, _, calls = workflow
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", "offline-owner-test-key-other")
    assert cli.main(["owner-task", "execute", *args, *flags]) == 1
    assert "wrong_credential_binding" in capsys.readouterr().err and not calls
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", "offline-owner-test-key-one")
    for withheld in ("--allow-provider", "--share-file", "--accept-cost"):
        assert cli.main(["owner-task", "execute", *args, *[x for x in flags if x != withheld]]) == 1
    capsys.readouterr()
    assert cli.main(["owner-task", "execute", *args, *flags]) == 0, capsys.readouterr().err
    report = json.loads(capsys.readouterr().out)
    assert report["attempt_state"] == "succeeded" and report["task_state"] == "review"
    assert calls == ["gpt-5.4"]
    assert cli.main(["owner-task", "execute", *args, *flags]) == 0
    assert json.loads(capsys.readouterr().out) == report
    changed = list(args)
    changed[changed.index("--model") + 1] = "gpt-5.2"
    assert cli.main(["owner-task", "execute", *changed, *flags]) == 1
    assert "task_binding_changed" in capsys.readouterr().err and calls == ["gpt-5.4"]
    native, data = owner_task.export_review(state, project, run)
    assert (
        native["artifact_sha256"] == hashlib.sha256(data).hexdigest() == report["artifact_sha256"]
    )
    assert data == b"Add a zero-input test." and not report["release_authorized"]


def test_revoked_plugin_prevents_external_request(workflow, monkeypatch, capsys):
    state, project, run, args, flags, pl, calls = workflow
    assert cli.main([*pl, "disable", "codex-cli", "--expected", "2"]) == 0
    from mandor import owner_task_cli

    monkeypatch.setattr(
        owner_task_cli, "_selection", lambda *a, **kw: pytest.fail("revoked input read")
    )
    capsys.readouterr()
    assert cli.main(["owner-task", "execute", *args, *flags]) == 1
    assert not calls and owner_task.read_status(state, project, run)["attempt_state"] == "pending"


def test_reconcile_already_billed_native_result_after_disable(workflow, monkeypatch, capsys):
    state, project, run, args, flags, pl, calls = workflow
    complete = owner_task.complete

    def crash(*a, **kw):
        raise OSError("injected post-provider failure")

    monkeypatch.setattr(owner_task, "complete", crash)
    assert cli.main(["owner-task", "execute", *args, *flags]) == 3
    assert json.loads(capsys.readouterr().out)["attempt_state"] == "unknown" and len(calls) == 1
    assert cli.main([*pl, "disable", "codex-cli", "--expected", "2"]) == 0
    monkeypatch.delenv("MANDOR_CODEX_API_KEY")
    monkeypatch.setattr(owner_task, "complete", complete)
    capsys.readouterr()
    assert cli.main(["owner-task", "reconcile", *args]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["attempt_state"] == "succeeded" and result["decision"] == "HOLD"
    assert owner_task.read_status(state, project, run) == result and len(calls) == 1


def test_existing_external_admission_never_becomes_new_canonical_execution(workflow, capsys):
    from mandor.plugins import PluginRegistry
    from mandor.plugins.cli import local_principal

    state, project, run, args, flags, _, calls = workflow
    regpath = args[args.index("--registry") + 1]
    access, who = local_principal(project)
    with PluginRegistry(regpath, access=access, create=False) as reg:
        reg.admit_live(who, project, run, "codex-cli", 2, "e" * 64, scope_sha256="c" * 64)
    assert cli.main(["owner-task", "execute", *args, *flags]) == 1
    assert "existing_plugin_admission" in capsys.readouterr().err
    assert not calls and owner_task.read_status(state, project, run)["attempt_state"] == "pending"
    assert not list(state.glob("provider-*"))


def test_expiry_inside_provider_preflight_prevents_first_codex_request(workflow, monkeypatch):
    state, project, run, args, flags, _, calls = workflow
    real = codex_cli._live

    def expired_after_registry_admission(a, blob):
        with owner_task._store(state, write=True) as store, store.transaction(immediate=True) as db:
            db.execute("UPDATE leases SET expires_at='2000-01-01T00:00:00Z'")
        return real(a, blob)

    monkeypatch.setattr(codex_cli, "_live", expired_after_registry_admission)
    assert cli.main(["owner-task", "execute", *args, *flags]) != 0
    assert calls == []
    assert owner_task.read_status(state, project, run)["recovery"] == "unknown_observe_only"


def test_offline_mode_rejects_before_source_credential_or_claim(workflow, monkeypatch, capsys):
    from mandor import owner_task_cli

    state, project, run, args, flags, _, calls = workflow
    offline = state.parent / "offline-plugins.sqlite"
    pl = ["plugins", "--db", str(offline), "--project", project]
    for cmd in (
        ["install", "codex-cli", "--ref", "mode_ref=policy://operator/offline"],
        ["enable", "codex-cli", "--expected", "1"],
        ["pin", "codex-cli", "--run", run],
    ):
        assert cli.main([*pl, *cmd]) == 0, capsys.readouterr().err
    args = list(args)
    args[args.index("--registry") + 1] = str(offline)
    monkeypatch.setattr(
        owner_task_cli, "_selection", lambda *a, **kw: pytest.fail("offline input read")
    )
    for action, extra in (("enqueue", []), ("execute", flags)):
        assert cli.main(["owner-task", action, *args, *extra]) == 1
        assert "offline_plugin_not_eligible_for_owner_task" in capsys.readouterr().err
    assert not calls and owner_task.read_status(state, project, run)["attempt_state"] == "pending"
    assert not list(state.glob("provider-*"))
