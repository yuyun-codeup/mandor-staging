"""Source-shaped Orca fixtures. No actual Orca, sockets, credentials, or remote hosts."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from mandor.orca import local
from mandor.orca.contract import CAPABILITY, VERSION, OrcaError, Scope, doc, project_snapshot
from mandor.orca.handoff import Selection, check_receipt
from mandor.orca.service import OrcaObserver


@pytest.fixture
def scope(tmp_path):
    return Scope(
        "project-one", "repo-123", str(tmp_path / "repo"), str(tmp_path / "trees"), "rt-1", "a" * 40
    )


def envelope(result, runtime="rt-1"):
    return {"id": "request-1", "ok": True, "result": result, "_meta": {"runtimeId": runtime}}


def row(scope, path, *, main):
    return {
        "id": f"{scope.repo_id}::{path}",
        "repoId": scope.repo_id,
        "hostId": "local",
        "displayName": "PRIVATE-NAME",
        "comment": "PRIVATE-COMMENT",
        "isArchived": False,
        "workspaceStatus": "in-review" if main else "PRIVATE-STATE",
        "git": {
            "path": path,
            "head": scope.primary_head if main else "b" * 40,
            "branch": "refs/heads/PRIVATE-BRANCH",
            "isMainWorktree": main,
            "isBare": False,
        },
    }


@pytest.fixture
def packet(scope):
    return {
        "schema": 1,
        "project_id": scope.project,
        "captured_at": 10_000,
        "status": envelope(
            {
                "target": {"kind": "local"},
                "app": {"running": True, "pid": 99, "desktopWindowStatus": "available"},
                "runtime": {
                    "reachable": True,
                    "runtimeId": scope.runtime_id,
                    "appVersion": VERSION,
                    "state": "ready",
                    "connectionState": "connected",
                    "capabilities": [CAPABILITY],
                },
                "graph": {"state": "ready"},
            }
        ),
        "repo": envelope(
            {
                "repo": {
                    "id": scope.repo_id,
                    "path": scope.repo_root,
                    "kind": "git",
                    "connectionId": None,
                    "executionHostId": "local",
                    "gitUsername": "PRIVATE-USERNAME",
                }
            }
        ),
        "listing": envelope(
            {
                "hostScope": {"hostIds": ["local"], "omittedHostIds": []},
                "totalCount": 2,
                "truncated": False,
                "worktrees": [
                    row(scope, scope.repo_root, main=True),
                    row(scope, scope.worktree_root + "/feature-one", main=False),
                ],
            }
        ),
    }


def test_projection_strips_names_absolute_paths_and_free_form_status(scope, packet):
    out = project_snapshot(packet, scope, now=10_001)
    assert out["source"] == "recorded" and not out["publish_authorized"]
    assert sorted(r["status"] for r in out["worktrees"]) == ["in-review", "unknown"]
    assert len({r["ref"] for r in out["worktrees"]}) == 2
    assert all(len(r["ref"]) == 64 for r in out["worktrees"])
    safe = json.dumps(out)
    for private in [
        scope.repo_root,
        scope.worktree_root,
        scope.repo_id,
        scope.runtime_id,
        "PRIVATE",
    ]:
        assert private not in safe


@pytest.mark.parametrize(
    ("keys", "value", "code"),
    [
        (("project_id",), "other", "project_scope_mismatch"),
        (("captured_at",), 9099, "stale_snapshot"),
        (("captured_at",), 10_001, "stale_snapshot"),
        (("schema",), True, "unsupported_schema"),
        (("status", "ok"), False, "runtime_unavailable"),
        (("status", "result", "target", "kind"), "environment", "remote_denied"),
        (("status", "result", "runtime", "reachable"), False, "runtime_unavailable"),
        (("status", "result", "runtime", "runtimeId"), "changed", "stale_runtime"),
        (("status", "result", "runtime", "appVersion"), "1.4.319", "unsupported_version"),
        (("status", "result", "runtime", "capabilities"), [], "capability_missing"),
        (("status", "result", "graph", "state"), "reloading", "runtime_not_ready"),
        (("repo", "_meta", "runtimeId"), "changed", "stale_runtime"),
        (("repo", "result", "repo", "id"), "unrelated", "repo_scope_mismatch"),
        (("repo", "result", "repo", "hiddenAt"), 9, "repo_scope_mismatch"),
        (("repo", "result", "repo", "executionHostId"), "runtime:other", "remote_denied"),
        (("repo", "result", "repo", "connectionId"), "ssh-1", "remote_denied"),
        (("listing", "result", "hostScope", "hostIds"), ["ssh:abc"], "unverified_host_scope"),
        (("listing", "result", "hostScope", "omittedHostIds"), ["local"], "unverified_host_scope"),
        (("listing", "result", "truncated"), True, "incomplete_listing"),
        (("listing", "result", "totalCount"), False, "incomplete_listing"),
        (("listing", "result", "worktrees", 0, "repoId"), "foreign", "repo_scope_mismatch"),
        (("listing", "result", "worktrees", 0, "isArchived"), True, "hidden_or_unknown"),
        (
            ("listing", "result", "worktrees", 0, "runtimeOwnerEnvironmentId"),
            "other",
            "remote_denied",
        ),
        (("listing", "result", "worktrees", 0, "git", "head"), "c" * 40, "reviewed_head_drift"),
        (("listing", "result", "worktrees", 0, "git", "head"), "0" * 40, "invalid_pin"),
        (("listing", "result", "worktrees", 1, "id"), "foreign::/x", "path_scope_mismatch"),
        (("listing", "result", "worktrees", 1, "workspaceStatus"), {}, "malformed"),
    ],
)
def test_import_refusals(scope, packet, keys, value, code):
    target = packet
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    with pytest.raises(OrcaError, match=f"^{code}$"):
        project_snapshot(packet, scope, now=10_000)


def test_list_requires_exactly_one_primary_and_disallows_path_escape(scope, packet):
    listing = packet["listing"]["result"]
    listing["worktrees"] = [row(scope, "/foreign/outside", main=False)]
    listing["totalCount"] = 1
    with pytest.raises(OrcaError, match="path_scope_mismatch"):
        project_snapshot(packet, scope, now=10_000)
    listing["worktrees"] = [row(scope, scope.worktree_root + "/only-feature", main=False)]
    with pytest.raises(OrcaError, match="missing_primary"):
        project_snapshot(packet, scope, now=10_000)
    listing["worktrees"] *= 2
    listing["totalCount"] += 1
    with pytest.raises(OrcaError, match="duplicate_worktree"):
        project_snapshot(packet, scope, now=10_000)


@pytest.mark.parametrize("raw", [b"{}", b'{"a":1,"a":2}', b"[]", b'{"a":NaN}', b"\xff"])
def test_json_requires_valid_unambiguous_bounded_object(raw):
    if raw == b"{}":
        assert doc(raw) == {}
    else:
        with pytest.raises(OrcaError, match="malformed"):
            doc(raw)
    with pytest.raises(OrcaError, match="output_limit"):
        doc(b" " * (local.MAX_BYTES + 1))


@pytest.fixture
def fake_cli(tmp_path, scope, packet, monkeypatch):
    if sys.platform not in {"linux", "darwin"}:
        pytest.skip("POSIX Orca wrapper contract")
    profile = tmp_path / scope.project
    profile.mkdir(mode=0o700)
    binary = tmp_path / ("orca-ide" if sys.platform == "linux" else "orca")
    # This executable only serves pre-recorded JSON. No network or real provider is installed.
    script = (
        f"#!{sys.executable}\n"
        + """\
import json, os, sys, time
from pathlib import Path
p = Path(os.environ["ORCA_USER_DATA_PATH"])
assert os.getcwd() == "/" and os.environ["ORCA_DISABLE_BUN_AOT_RUNTIME"] == "1"
assert not any(k in os.environ for k in ("ORCA_ENVIRONMENT","ORCA_CLI_COMMAND","GITHUB_TOKEN","PYTHONPATH","NODE_OPTIONS","SSH_AUTH_SOCK"))
args = sys.argv[1:]
with (p / "calls").open("a") as out:
    print(json.dumps(args), file=out)
mode = (p / "mode").read_text()
if args == ["--version"]:
    print("1.4.318")
    sys.exit(0)
packet = json.loads((p / "records").read_text())
if mode == "unavailable":
    print("PRIVATE-STDERR", file=sys.stderr)
    sys.exit(3)
if mode == "hang":
    time.sleep(1.5)
if mode == "flood":
    print("X" * 300000)
    sys.exit(0)
if args == ["status","--environment","local","--json"]:
    print(json.dumps(packet["status"]))
elif args == ["repo","show","--repo","id:repo-123","--environment","local","--json"]:
    print(json.dumps(packet["repo"]))
else:
    raise SystemExit(4)
"""
    )
    binary.write_text(script)
    binary.chmod(0o700)
    assert hashlib.sha256(binary.read_bytes()).hexdigest() != local._WRAPPERS[sys.platform][1]
    (profile / "records").write_text(json.dumps(packet))
    (profile / "mode").write_text("ok")
    return local.Desktop(binary, profile)


def trust_test_launcher(desktop, monkeypatch):
    monkeypatch.setattr(local, "_profile_parent", lambda: desktop.profile.parent)
    monkeypatch.setitem(local._INSTALLATIONS, sys.platform, (desktop.executable,))
    monkeypatch.setitem(
        local._WRAPPERS,
        sys.platform,
        (
            desktop.executable.name,
            hashlib.sha256(desktop.executable.read_bytes()).hexdigest(),
        ),
    )


def test_explicit_probe_approved_fixed_calls_and_scrubbed_environment(scope, fake_cli, monkeypatch):
    for key in (
        "ORCA_ENVIRONMENT",
        "ORCA_CLI_COMMAND",
        "GITHUB_TOKEN",
        "NODE_OPTIONS",
        "SSH_AUTH_SOCK",
    ):
        monkeypatch.setenv(key, "PRIVATE-IGNORED")
    o = OrcaObserver(Mock(), Mock(), scope, desktop=fake_cli)
    with pytest.raises(OrcaError, match="untrusted_installation"):
        o.doctor()
    trust_test_launcher(fake_cli, monkeypatch)
    assert o.doctor()["runtime"] == "not_probed"
    with pytest.raises(OrcaError, match="local_read_not_authorized"):
        o.local_status()
    assert not (fake_cli.profile / "calls").exists()
    result = o.local_status(allow_local_read=True)
    assert result["repo_scope"] == "matched" and result["worktree_discovery"] == "snapshot_only"
    calls = [json.loads(line) for line in (fake_cli.profile / "calls").read_text().splitlines()]
    assert calls == [
        ["--version"],
        ["status", "--environment", "local", "--json"],
        ["repo", "show", "--repo", "id:repo-123", "--environment", "local", "--json"],
        ["status", "--environment", "local", "--json"],
    ]


@pytest.mark.parametrize(
    ("mode", "error"),
    [("unavailable", "runtime_unavailable"), ("hang", "deadline"), ("flood", "output_limit")],
)
def test_fixed_process_failures(scope, fake_cli, monkeypatch, mode, error):
    trust_test_launcher(fake_cli, monkeypatch)
    if mode == "hang":
        monkeypatch.setattr(local, "DEADLINE_SECONDS", 0.6)
    (fake_cli.profile / "mode").write_text(mode)
    with pytest.raises(OrcaError, match=f"^{error}$"):
        OrcaObserver(Mock(), Mock(), scope, desktop=fake_cli).local_status(allow_local_read=True)


def test_require_precedes_artifact_read_and_process(scope, tmp_path):
    registry = Mock()
    registry.require.side_effect = PermissionError("denied")
    principal = object()
    o = OrcaObserver(registry, principal, scope)
    with pytest.raises(PermissionError):
        o.workspace_snapshot(tmp_path / "not-present")
    with pytest.raises(PermissionError):
        o.local_status(allow_local_read=True)
    registry.require.assert_called_with(principal, scope.project, "orca", "observe")


def test_recorded_file_at_boundary_and_symlink_denial(scope, packet, tmp_path):
    path = tmp_path / "snapshot.json"
    packet["captured_at"] = int(time.time())
    path.write_text(json.dumps(packet))
    o = OrcaObserver(Mock(), Mock(), scope)
    assert o.workspace_snapshot(path)["source"] == "recorded"
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OrcaError, match="unsafe_path"):
        o.workspace_snapshot(link)
    if os.name == "posix":
        path.chmod(0o666)
        with pytest.raises(OrcaError, match="unsafe_path"):
            o.workspace_snapshot(path)


def test_verified_instance_identity_survives_a_rename_in_scope(scope, packet):
    row = packet["listing"]["result"]["worktrees"][1]
    row.update(
        instanceId="checkout-1",
        identity={
            "executionHostId": "local",
            "instanceId": "checkout-1",
            "key": "wt2:local:checkout-1",
        },
    )

    def instance():
        return next(
            r["ref"]
            for r in project_snapshot(packet, scope, now=10_000)["worktrees"]
            if r["identity_kind"] == "instance"
        )

    before = instance()
    row["git"]["path"] = scope.worktree_root + "/renamed"
    row["id"] = scope.repo_id + "::" + row["git"]["path"]
    assert instance() == before
    row["identity"]["executionHostId"] = "ssh:foreign"
    with pytest.raises(OrcaError, match="remote_denied"):
        instance()
    row["identity"]["executionHostId"] = "local"
    row["instanceId"] = "different-occupant"
    with pytest.raises(OrcaError, match="identity_mismatch"):
        instance()


@pytest.mark.parametrize("key", ["removing", "prunable", "removalRecorded", "removalError"])
def test_worktree_pending_deletion_is_not_reported_as_current(scope, packet, key):
    packet["listing"]["result"]["worktrees"][1]["git"][key] = True
    with pytest.raises(OrcaError, match="stale_worktree"):
        project_snapshot(packet, scope, now=10_000)


def handoff_inputs(tmp_path, scope, provider):
    repo = Path(scope.repo_root)
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    code = b"def count(items):\n    return len(items)\n"
    (repo / "small.py").write_bytes(code)
    subprocess.run(["git", "-C", str(repo), "add", "small.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=QA", "-c",
                    "user.email=qa@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm",
                    "test fixture"], check=True)
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip()
    scoped = replace(scope, primary_head=commit)
    selected = Selection(provider, "task-1", "small.py", hashlib.sha256(code).hexdigest(),
                         tmp_path / "receipt", tmp_path / "artifact")
    text = b"PRIVATE-SUGGESTION"
    selected.artifact.write_bytes(text)
    selected.artifact.chmod(0o600)
    metadata = {
        "schema": 1, "project_id": scoped.project, "run_key": selected.run_key,
        "input_sha256": selected.source_sha256, "commit_sha": commit,
        "artifact_sha256": hashlib.sha256(text).hexdigest(), "publish_authorized": False,
        "release_authorized": False,
    }
    profiles = {
        "codex": {"source": "owner_codex_cli", "provider": "openai", "adapter": "codex_cli",
                      "state": "review_pending", "model": "gpt-5", "cli_version": "0.180.0",
                      "model_binding": "requested_or_dated_provider_model", "replayed": True},
        "claude": {"source": "operator_invoked", "provider": "anthropic", "adapter": "claude-code",
                       "state": "succeeded", "model": "haiku", "cli_version": "2.1.358",
                       "reason": "proposal_saved", "review_pending": True,
                       "source_name_sha256": hashlib.sha256(b"small.py").hexdigest()},
        "grok": {"source": "owner_grok_xai_responses", "provider": "grok", "adapter": "xai_responses",
                     "state": "review_pending", "model": "grok-4", "attempt": 1},
    }
    selected.receipt.write_text(json.dumps(metadata | profiles[provider]))
    selected.receipt.chmod(0o600)
    return scoped, selected


@pytest.mark.parametrize("provider", ["codex", "claude", "grok"])
def test_desktop_handoff_with_real_local_git_and_recorded_provider(
    scope, fake_cli, monkeypatch, tmp_path, provider
):
    scope, selected = handoff_inputs(tmp_path, scope, provider)
    trust_test_launcher(fake_cli, monkeypatch)
    obs = OrcaObserver(Mock(), Mock(), scope, desktop=fake_cli)
    with pytest.raises(OrcaError, match="local_read_not_authorized"):
        obs.handoff(selected)
    assert not (fake_cli.profile / "calls").exists()
    out = obs.handoff(selected, allow_local_read=True)
    assert out["desktop"]["source"] == "local_cli" and out["provider_profile"] == provider
    assert out["new_provider_calls"] == 0 and out["decision"] == "HOLD"
    assert out["session_discovery"] == "not_performed" and not out["agent_invoked_by_orca"]
    assert not out["independently_attested_provider_call"] and not out["release_authorized"]
    assert len((fake_cli.profile / "calls").read_text().splitlines()) == 4
    for private in ("PRIVATE", str(tmp_path), selected.file, selected.run_key, scope.repo_id):
        assert private not in json.dumps(out)


@pytest.mark.parametrize(("key", "value"), [
    ("state", "unknown"), ("project_id", "foreign"), ("run_key", "other"),
    ("schema", True), ("release_authorized", 0), ("provider", "other"),
    ("input_sha256", "f" * 64), ("artifact_sha256", "f" * 64),
    ("commit_sha", "f" * 40), ("extra_untrusted_text", "do not display"),
])
def test_handoff_invalid_receipt_never_starts_desktop(scope, fake_cli, tmp_path, key, value):
    scope, chosen = handoff_inputs(tmp_path, scope, "codex")
    record = json.loads(chosen.receipt.read_text())
    record[key] = value
    chosen.receipt.write_text(json.dumps(record))
    with pytest.raises(OrcaError):
        OrcaObserver(Mock(), Mock(), scope, desktop=fake_cli).handoff(chosen, allow_local_read=True)
    assert not (fake_cli.profile / "calls").exists()


def test_handoff_private_regular_files_and_no_workspace_reads(scope, tmp_path):
    scope, selected = handoff_inputs(tmp_path, scope, "claude")
    link = tmp_path / "link"
    link.symlink_to(selected.artifact)
    with pytest.raises(OrcaError):
        check_receipt(scope, replace(selected, artifact=link))
    hard = tmp_path / "hard"
    os.link(selected.artifact, hard)
    with pytest.raises(OrcaError, match="unsafe_evidence"):
        check_receipt(scope, selected)
    hard.unlink()
    selected.artifact.chmod(0o644)
    with pytest.raises(OrcaError):
        check_receipt(scope, selected)
    with pytest.raises(OrcaError, match="outside_workspace"):
        check_receipt(scope, replace(selected, artifact=Path(scope.repo_root) / "small.py"))


def test_handoff_real_git_drift_and_plugin_binding_change(scope, fake_cli, monkeypatch, tmp_path):
    scope, selected = handoff_inputs(tmp_path, scope, "codex")
    trust_test_launcher(fake_cli, monkeypatch)
    registry = Mock()
    registry.require.side_effect = [Mock(revision=2), Mock(revision=2), Mock(revision=3)]
    with pytest.raises(OrcaError, match="plugin_revision_changed"):
        OrcaObserver(registry, Mock(), scope, desktop=fake_cli).handoff(selected, allow_local_read=True)
    subprocess.run(["git", "-C", scope.repo_root, "-c", "user.name=QA", "-c",
                    "user.email=qa@example.invalid", "-c", "commit.gpgsign=false", "commit",
                    "--allow-empty", "-qm", "new HEAD"], check=True)
    calls = (fake_cli.profile / "calls").read_bytes()
    with pytest.raises(OrcaError, match="reviewed_git_binding_mismatch"):
        OrcaObserver(Mock(), Mock(), scope, desktop=fake_cli).handoff(selected, allow_local_read=True)
    assert (fake_cli.profile / "calls").read_bytes() == calls
