"""A real adapter graph with a controlled HTTP boundary and no provider accounts."""

import json
import sqlite3

import pytest

from mandor.cli import main
from mandor.plugins.catalog import GITHUB_ACTIONS, OPERATOR
from mandor.plugins.cli import local_principal
from mandor.plugins.models import PluginError
from mandor.plugins.registry import PluginRegistry
from mandor.sandbox_actions import WORKFLOW_PATH
from mandor.sandbox_config import CONFIG

SHA = "ab" * 20


def test_github_registry_native_adapter_exact_pin_and_consent(tmp_path, monkeypatch, capsys):
    calls = []

    def controlled_get(self, path, *, token):
        assert token == "ghs_controlled"
        calls.append(path)
        if path.endswith("/actions/runs/27"):
            result = {
                "id": 27, "repository": {"id": 8}, "head_repository": {"id": 8}, "workflow_id": 9,
                "run_attempt": 2, "event": "workflow_dispatch", "path": WORKFLOW_PATH,
                "head_branch": "pilot", "head_sha": SHA, "status": "in_progress", "conclusion": None,
            }
        elif path.endswith(SHA):
            result = {"sha": SHA}
        else:
            assert path == "/repos/owner/repo"
            result = {"id": 8, "full_name": "owner/repo"}
        return 200, json.dumps(result).encode()

    monkeypatch.setattr("mandor.sandbox_github._DirectHttps.get", controlled_get)
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "ghs_controlled")
    db, config = str(tmp_path / "registry.db"), tmp_path / "cfg.json"
    args = ["plugins", "--db", db, "--project", "alpha"]
    cfg = {"schema": CONFIG, "project_id": "alpha", "owner": "owner", "repo": "repo",
           "repository_id": 8, "workflow_id": 9, "branch": "pilot", "head_sha": SHA}
    config.write_text(json.dumps(cfg))
    output = tmp_path / "evidence.json"
    invoke = ["invoke", "github-actions", "--run", "work", "--revision", "2", "--config", str(config),
              "--evidence", str(output), "--run-id", "27", "--attempt", "2"]

    def cli(tail, code, prefix=None):
        assert main([*(args if prefix is None else prefix), *tail]) == code
        text = capsys.readouterr()
        return json.loads(text.out) if text.out else text.err

    assert not cli(["install", "github-actions", "--ref", "mode_ref=policy://operator/consent"], 0)["enabled"]
    assert "not_enabled" in cli([*invoke, "--allow-network"], 1)
    cli(["enable", "github-actions", "--expected", "1"], 0)
    assert "pin_not_found" in cli([*invoke, "--allow-network"], 1)
    cli(["pin", "github-actions", "--run", "work"], 0)
    assert "network_consent_required" in cli(invoke, 1)
    config.write_text(json.dumps({**cfg, "project_id": "bravo"}))
    assert "foreign_project" in cli([*invoke, "--allow-network"], 1)
    assert not calls and not output.exists()
    config.write_text(json.dumps(cfg))
    result = cli([*invoke, "--allow-network"], 3)
    assert result["receipt"] == json.loads(output.read_text())
    assert result["receipt"]["state"] == "running" and result["admission"]["plugin_id"] == "github-actions"
    record = cli(["admission", "github-actions", "--run", "work"], 0)
    from mandor.plugins.provenance import receipt_scope_sha256

    assert record["receipt_scope_sha256"] == receipt_scope_sha256("github-actions", result["receipt"])
    assert record["receipt_scope_sha256"] != receipt_scope_sha256("github-actions", {**result["receipt"], "run_id": 28})
    assert record == {k: v for k, v in result["admission"].items() if k != "reused"}
    assert len(calls) == 3 and result["admission"]["revision"] == 2
    second = invoke.copy()
    second[second.index(str(output))] = str(tmp_path / "second.json")
    second[second.index("27")] = "28"
    assert "admission_conflict" in cli([*second, "--allow-network"], 1)
    cli(["configure", "github-actions", "--expected", "2", "--ref", "mode_ref=policy://operator/offline"], 0)
    assert "stale_pin" in cli([*invoke, "--allow-network"], 1)
    cli(["pin", "github-actions", "--run", "offline"], 0)
    second[second.index("work")] = "offline"
    second[second.index("2")] = "3"
    assert "offline_only" in cli([*second, "--allow-network"], 1)
    cli(["rollback", "github-actions", "--to", "2", "--expected", "3"], 0)
    assert "stale_pin" in cli([*invoke, "--allow-network"], 1)
    cli(["disable", "github-actions", "--expected", "4"], 0)
    assert "not_enabled" in cli([*invoke, "--allow-network"], 1)
    assert len(calls) == 3


def test_foreign_principal_cannot_use_a_pin_and_historical_schema_upgrades(tmp_path):
    path = tmp_path / "plugins.db"
    admin_access, admin = local_principal("alpha", management=True)
    _, foreign = local_principal("bravo")
    with PluginRegistry(path, access=admin_access) as reg:
        reg.install(admin, "alpha", GITHUB_ACTIONS, {"mode_ref": OPERATOR})
        reg.change(admin, "alpha", "github-actions", "enable", expected_revision=1)
        reg.pin(admin, "alpha", "task", "github-actions")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE plugin_admissions")
        conn.execute("PRAGMA user_version=1")
    with PluginRegistry(path, access=admin_access, read_only=True) as reg:
        assert reg.snapshot(admin, "alpha", "task", "github-actions").revision == 2
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    with PluginRegistry(path, access=admin_access, create=False) as reg:
        with pytest.raises(PluginError, match="access_denied"):
            reg.admit_live(foreign, "alpha", "task", "github-actions", 2, "a" * 64, scope_sha256="b" * 64)
        assert reg.admit_live(admin, "alpha", "task", "github-actions", 2, "a" * 64, scope_sha256="b" * 64)["revision"] == 2
        assert reg.admit_live(admin, "alpha", "task", "github-actions", 2, "a" * 64, scope_sha256="b" * 64)["reused"]


@pytest.mark.parametrize("missing", ["allow_provider", "share_file", "accept_cost"])
def test_codex_registry_denial_precedes_source_or_credential_reads(tmp_path, missing, monkeypatch):
    from argparse import Namespace

    from mandor.plugins.catalog import CODEX_CLI
    from mandor.plugins.live import invoke_pinned

    def forbidden(*_args, **_kwargs):
        pytest.fail("provider/source access before authorization")

    monkeypatch.setattr("mandor.codex_cli.prepare_review", forbidden)
    access, who = local_principal("alpha", management=True)
    with PluginRegistry(tmp_path / "store", access=access) as reg:
        reg.install(who, "alpha", CODEX_CLI, {"mode_ref": OPERATOR})
        reg.change(who, "alpha", "codex-cli", "enable", expected_revision=1)
        reg.pin(who, "alpha", "task", "codex-cli")
        args = Namespace(allow_provider=True, share_file=True, accept_cost=True)
        setattr(args, missing, False)
        with pytest.raises(PluginError, match="source_provider_cost_consents_required"):
            invoke_pinned(reg, who, "alpha", "task", "codex-cli", expected_revision=2, args=args)
        with pytest.raises(PluginError, match="stale_pin"):
            invoke_pinned(reg, who, "alpha", "task", "codex-cli", expected_revision=3, args=args)
        with pytest.raises(PluginError, match="pin_not_found"):
            invoke_pinned(reg, who, "alpha", "new", "codex-cli", expected_revision=2, args=args)


def test_legacy_v2_admission_not_reinterpreted_as_verified_output(tmp_path):
    path = tmp_path / "registry.db"
    access, admin = local_principal("alpha", management=True)
    with PluginRegistry(path, access=access) as reg:
        reg.install(admin, "alpha", GITHUB_ACTIONS, {"mode_ref": OPERATOR})
        reg.change(admin, "alpha", "github-actions", "enable", expected_revision=1)
        reg.pin(admin, "alpha", "task", "github-actions")
        reg.admit_live(admin, "alpha", "task", "github-actions", 2, "a" * 64, scope_sha256="b" * 64)
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE plugin_admissions DROP COLUMN receipt_scope_sha256")
        db.execute("PRAGMA user_version=2")
    with PluginRegistry(path, access=access, read_only=True) as reg:
        assert reg.admission(admin, "alpha", "task", "github-actions")["receipt_scope_sha256"] is None
    with PluginRegistry(path, access=access, create=False) as reg:
        assert reg.admission(admin, "alpha", "task", "github-actions")["receipt_scope_sha256"] is None
        with pytest.raises(PluginError, match="receipt_scope_unconfirmed"):
            reg.admit_live(admin, "alpha", "task", "github-actions", 2, "a" * 64, scope_sha256="b" * 64)


def test_completed_native_receipt_does_not_inherit_different_admission():
    from mandor.plugins.live import InvocationResult
    from mandor.plugins.provenance import receipt_scope_sha256

    report = {"project_id": "p", "run_key": "r", "source": "owner_codex_cli", "provider": "openai",
              "adapter": "codex_cli", "cli_version": "0.180.0", "model": "gpt-example",
              "commit_sha": "c" * 40, "input_sha256": "e" * 64, "state": "review_pending"}
    admission = {"plugin_id": "codex-cli", "receipt_scope_sha256": receipt_scope_sha256("codex-cli", report)}
    assert InvocationResult(admission, report, 0).receipt is report
    with pytest.raises(PluginError, match="receipt_scope_mismatch"):
        InvocationResult(admission, {**report, "input_sha256": "f" * 64}, 0)
