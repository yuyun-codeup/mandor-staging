"""Owner entry points join genuine local task/registry/desk/restore across controlled external peers."""

import copy
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_owner_test_journey import controlled_coding
from test_sandbox_draft import API, ROOT

from mandor.cli import main
from mandor.sandbox_config import CONFIG


@pytest.mark.parametrize(
    ("provider", "model", "plugin", "capability"),
    [
        ("codex", "gpt-5.4", "codex-cli", "review"),
        ("claude", "haiku", "claude-code", "propose_test"),
        ("grok", "grok-4.20-0309-reasoning", "grok", "review"),
    ],
)
def test_full_canonical_owner_journey(
    tmp_path, monkeypatch, capsys, provider, model, plugin, capability
):
    def cli(*argv, code=0):
        rc = main([str(x) for x in argv])
        record = capsys.readouterr()
        assert rc == code, (argv[:2], record)
        return json.loads(record.out or record.err)

    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    data = b"def twice(x): return x + x\n"
    (repo / "scope.py").write_bytes(data)
    subprocess.run([*git, "add", "scope.py"], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "source",
        ],
        check=True,
    )
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    checksum = hashlib.sha256(data).hexdigest()
    project = "lab"
    config = {
        "schema": CONFIG,
        "project_id": project,
        "owner": "example",
        "repo": "sandbox",
        "repository_id": 8,
        "head_sha": head,
        "branch": "source",
        "workflow_id": 12,
    }
    target = tmp_path / "config.json"
    target.write_text(json.dumps(config))
    session = tmp_path / "session"

    def wizard(step, *args, code=0):
        return cli("owner-test", step, "--session", session, *args, code=code)

    api = API()
    routes = api.routes
    workflow = copy.deepcopy(routes[f"{ROOT}/actions/runs/45"])
    workflow.update(id=44, head_sha=head, head_branch="source", run_attempt=2)
    routes[f"{ROOT}/actions/runs/44"] = workflow
    jobs = copy.deepcopy(routes[f"{ROOT}/actions/runs/45/attempts/1/jobs?per_page=100"])
    jobs["jobs"][0].update(id=673, run_id=44, head_sha=head, run_attempt=2)
    routes[f"{ROOT}/actions/runs/44/attempts/2/jobs?per_page=100"] = jobs
    routes[f"{ROOT}/git/commits/{head}"] = {"sha": head}
    routes[f"{ROOT}/issues/8"] = {
        "number": 8,
        "id": 850,
        "state": "open",
        "repository_url": "https://api.github.com" + ROOT,
    }
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "ghs_fixture")
    monkeypatch.setattr(
        "mandor.sandbox_github._DirectHttps.get", lambda self, path, *, token: api.get(path, token)
    )
    wizard(
        "init",
        "--target",
        target,
        "--checkout",
        repo,
        "--file",
        "scope.py",
        "--source-sha256",
        checksum,
        "--source-run-id",
        44,
        "--source-attempt",
        2,
        "--issue",
        8,
        "--provider",
        provider,
        "--model",
        model,
        "--execution-mode",
        "canonical",
    )
    wizard("source-observe", "--allow-github-read")
    summary = wizard("status")
    run = summary["coding_run_key"]
    assert summary["next"]["step"] == "canonical-enqueue"
    db = tmp_path / "plugins.sqlite"
    reg = ["plugins", "--project", project, "--db", db]
    cli(*reg, "install", plugin, "--ref", "mode_ref=policy://operator/consent")
    cli(*reg, "enable", plugin, "--expected", 1)
    cli(*reg, "pin", plugin, "--run", run)
    baseline = tmp_path / "state"
    baseline.mkdir(mode=0o700)
    account = tmp_path / "account.json"
    with controlled_coding(provider, tmp_path, monkeypatch) as (calls, tool):
        cli(
            "owner-task",
            "bind-credential",
            "--project",
            project,
            "--provider",
            provider,
            "--account-file",
            account,
        )
        common = ["--registry", db, "--account-file", account, "--plugin-revision", 2]
        wizard("canonical-enqueue", "--state-dir", baseline, *common[:-1], 99, code=2)
        assert not (session / "canonical-route.json").exists() and not calls
        wizard("canonical-enqueue", "--state-dir", baseline, *common)
        other = tmp_path / "other"
        other.mkdir(mode=0o700)
        assert (
            wizard("canonical-enqueue", "--state-dir", other, *common, code=2)["reason"]
            == "canonical_route_already_pinned"
        )
        assert wizard("status")["next"]["step"] == "canonical-execute"
        flags = [
            "--allow-github-read",
            "--confirm-sha256",
            checksum,
            "--allow-provider",
            "--share-file",
            "--accept-cost",
            *tool,
        ]
        if provider == "codex":
            from mandor import codex_runtime

            tool[1].write_bytes(b"controlled offline Codex tool archive")
            raw = tool[1].read_bytes()
            monkeypatch.setattr(
                codex_runtime,
                "native_asset",
                lambda: ("controlled", len(raw), hashlib.sha256(raw).hexdigest()),
            )
        if tool:
            invalid = tmp_path / "unverified-tool"
            invalid.write_bytes(b"wrong native release")
            wizard("canonical-execute", *flags[:-2], "--tool", invalid, code=2)
            assert not calls and not (session / "canonical-admission.json").exists()
        key = {
            "grok": "MANDOR_XAI_API_KEY",
            "claude": "ANTHROPIC_API_KEY",
            "codex": "MANDOR_CODEX_API_KEY",
        }[provider]
        token = os.environ[key]
        monkeypatch.delenv(key)
        wizard("canonical-execute", *flags, code=2)
        monkeypatch.setenv(key, "wrong-local-credential-not-real")
        wizard("canonical-execute", *flags, code=2)
        assert not calls and not (session / "canonical-admission.json").exists()
        monkeypatch.setenv(key, token)
        routes[f"{ROOT}/issues/8"]["id"] = 851
        wizard("canonical-execute", *flags, code=2)
        assert not calls and not (session / "canonical-admission.json").exists()
        routes[f"{ROOT}/issues/8"]["id"] = 850
        imported = tmp_path / "independent-session-before-enqueue"
        imported.mkdir(mode=0o700)
        # These are pre-dispatch owner artifacts from init+source-observe, not a copied reservation.
        for file in (
            "selection.json",
            "selection-seal.json",
            "source-target.json",
            "source-actions.json",
            "issue.json",
        ):
            shutil.copyfile(session / file, imported / file)
            (imported / file).chmod(0o600)
        assert (
            wizard("import-canonical", "--state-dir", other, code=2)["reason"]
            == "canonical_import_outside_route"
        )
        report = wizard("canonical-execute", *flags)
        assert report["attempt_state"] == "succeeded" and report["gate_state"] == "waiting"
        assert len(calls) == 1
        assert wizard("canonical-execute", *flags)["artifact_sha256"] == report["artifact_sha256"]
        assert len(calls) == 1

        def independent(step, *args, code=0):
            return cli("owner-test", step, "--session", imported, *args, code=code)

        # A read interrupted after selecting valid A must never turn into paid dispatch B.
        from mandor.owner_test import steps

        def crash_after_origin(*args, **kwargs):
            raise OSError("simulated interruption after committing imported origin")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(steps, "canonical", crash_after_origin)
            independent("import-canonical", "--state-dir", baseline, code=2)
        assert (imported / "canonical-import.json").exists() and not (
            imported / "coding.json"
        ).exists()
        assert independent("status")["next"]["step"] == "import-canonical"
        independent("canonical-enqueue", "--state-dir", other, *common, code=2)
        assert len(calls) == 1 and not list(other.iterdir())

        if provider == "grok":
            # True separate processes compete for one initially undecided session,
            # a different valid registry and state root (not mere sequential mocks).
            race = tmp_path / "racing-session"
            race.mkdir(mode=0o700)
            for file in (
                "selection.json",
                "selection-seal.json",
                "source-target.json",
                "source-actions.json",
                "issue.json",
            ):
                shutil.copyfile(session / file, race / file)
                (race / file).chmod(0o600)
            db2 = tmp_path / "second-registry.sqlite"
            other_reg = ["plugins", "--project", project, "--db", db2]
            cli(*other_reg, "install", plugin, "--ref", "mode_ref=policy://operator/consent")
            cli(*other_reg, "enable", plugin, "--expected", 1)
            cli(*other_reg, "pin", plugin, "--run", run)
            route_b = tmp_path / "other-ready-state"
            route_b.mkdir(mode=0o700)

            def separate(argv):
                return subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "mandor",
                        "owner-test",
                        argv[0],
                        "--session",
                        str(race),
                        *(str(x) for x in argv[1:]),
                    ],
                    cwd=tmp_path,
                    env={
                        **os.environ,
                        "PYTHONPATH": os.pathsep.join(str(x) for x in sys.path if x),
                    },
                    capture_output=True,
                    timeout=15,
                    check=False,
                )

            cmds = [
                ["import-canonical", "--state-dir", baseline],
                [
                    "canonical-enqueue",
                    "--registry",
                    db2,
                    "--account-file",
                    account,
                    "--state-dir",
                    route_b,
                    "--plugin-revision",
                    2,
                ],
            ]
            with ThreadPoolExecutor(max_workers=2) as workers:
                ran = list(workers.map(separate, cmds))
            assert sorted(o.returncode for o in ran) == [0, 2], [
                (o.returncode, o.stderr[:100]) for o in ran
            ]
            assert (race / "canonical-import.json").exists() != (
                race / "canonical-route.json"
            ).exists()
            assert not (race / "canonical-admission.json").exists() and len(calls) == 1
        independent("import-canonical", "--state-dir", baseline)
        assert (
            independent("import-canonical", "--state-dir", baseline)["artifact_sha256"]
            == report["artifact_sha256"]
        )
        assert (
            independent("canonical-enqueue", "--state-dir", other, *common, code=2)["reason"]
            == "completed_or_imported_task_cannot_be_redispatched"
        )
        independent("canonical-execute", *flags, code=2)
        assert (
            independent("import-canonical", "--state-dir", other, code=2)["reason"]
            == "canonical_import_origin_differs"
        )
        assert len(calls) == 1 and not list(other.iterdir())
    observed = wizard("registry", "--registry", db)
    assert (
        observed["capability"] == capability
        and observed["state"] == "registry_admission_bound_to_native_receipt"
    )
    assert len(observed["receipt_scope_sha256"]) == 64
    with sqlite3.connect(db) as con:
        con.execute("UPDATE plugin_admissions SET receipt_scope_sha256=?", ("0" * 64,))
    assert (
        wizard("registry", "--registry", db, code=2)["reason"]
        == "native_receipt_and_admission_differ"
    )
    with sqlite3.connect(db) as con:
        con.execute(
            "UPDATE plugin_admissions SET receipt_scope_sha256=?",
            (observed["receipt_scope_sha256"],),
        )
    assets = tmp_path / "assets"
    assets.mkdir()
    desk = wizard(
        "canonical-desk",
        "--state-dir",
        baseline,
        "--output",
        tmp_path / "desk.sqlite",
        "--assets",
        assets,
    )
    assert desk["browser_launched"] is False and desk["state"] == "sealed_canonical_graph_read_back"
    assert wizard("status")["steps"]["canonical_desk"] == "sealed_canonical_graph_read_back"
    artifact = report["artifact_sha256"]
    backup = tmp_path / "backup"
    recovered = tmp_path / "recovered"
    backup_args = [
        "--project",
        project,
        "--run",
        run,
        "--commit",
        head,
        "--artifact-sha256",
        artifact,
    ]
    snap = cli(
        "owner-backup", "snapshot", "--state-dir", baseline, "--output", backup, *backup_args
    )
    manifest = snap["manifest_sha256"]
    cli(
        "owner-backup",
        "restore",
        "--archive",
        backup,
        "--manifest-sha256",
        manifest,
        "--output",
        recovered,
        *backup_args,
    )
    proof = ["--archive", backup, "--manifest-sha256", manifest, "--confirm-artifact", artifact]
    wizard("verify-restored", "--restored", baseline, *proof, code=2)
    assert wizard("status")["steps"]["disposable_restore"] == "not_run"
    check = wizard("verify-restored", "--restored", recovered, *proof)
    assert check["state"] == "fresh_disposable_restore_read_back"
    assert not check["staging_rehearsal_proven"] and not check["release_authorized"]
    assert wizard("status")["steps"]["disposable_restore"] == check["state"]
