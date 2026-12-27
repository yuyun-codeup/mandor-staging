"""Operator CLI contracts: local-only setup, explicit read opt-in, and bound evidence."""

import json
import os
import stat
import sys
from types import SimpleNamespace

import pytest

from mandor import cli
from mandor.sandbox_config import CONFIG, read_json, validate_config, validate_observation


class _BackendError(Exception):
    def __init__(self, code):
        super().__init__("private transport diagnostic")
        self.code = code


def _config(path):
    value = {"schema": CONFIG, "project_id": "sandbox-local", "owner": "sample-org",
             "repo": "demo", "repository_id": 12, "head_sha": "a" * 40,
             "branch": "main", "workflow_id": 13}
    path.write_text(json.dumps(value))
    return value


def _observe(path, evidence, *extra):
    return cli.main(["sandbox", "observe", "--config", str(path), "--run-id", "14",
                     "--attempt", "1", "--evidence", str(evidence), *extra])


def test_init_doctor_and_offline_by_default(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.json"
    output = tmp_path / "evidence.json"
    monkeypatch.setitem(sys.modules, "mandor.sandbox_github", None)
    assert cli.main(["sandbox", "init", "--config", str(config)]) == 0
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    before = config.read_bytes()
    assert cli.main(["sandbox", "init", "--config", str(config)]) == 1
    assert config.read_bytes() == before
    assert cli.main(["sandbox", "doctor", "--config", str(config)]) == 1  # placeholders
    _config(config)
    capsys.readouterr()
    assert cli.main(["sandbox", "doctor", "--config", str(config)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["network_used"] is False and status["provider_verified"] is False
    assert _observe(config, output) == 2
    assert not output.exists()


@pytest.mark.parametrize("mutation", [
    {"endpoint": "https://example.invalid"}, {"repository_id": True}, {"workflow_id": 0},
    {"head_sha": "0" * 40}, {"branch": "a/../b"}, {"repo": "x/y"}, {"project_id": "ghp_fake"},
    {"schema": 1}, {"project_id": {"x": "y"}},
])
def test_malformed_config_fails_closed(tmp_path, mutation):
    with pytest.raises(ValueError):
        validate_config({**_config(tmp_path / "config.json"), **mutation})


@pytest.mark.parametrize("kind", ["link", "pipe", "oversize", "duplicate"])
def test_input_refuses_unsafe_or_ambiguous_file(tmp_path, kind):
    path = tmp_path / "input"
    if kind == "link":
        path.symlink_to(tmp_path / "absent")
    elif kind == "pipe":
        os.mkfifo(path)
    else:
        path.write_text(" " * 8193 if kind == "oversize" else '{"a":1,"a":2}')
    with pytest.raises((ValueError, OSError)):
        read_json(path)


@pytest.mark.parametrize(("state", "reason", "code"), [
    ("succeeded", "acceptance_job_passed", 0), ("running", "runner_active", 3),
    ("failed", "run_not_successful", 1), ("unknown", "unrecognized_run_state", 3),
])
def test_cli_writes_bounded_report_from_matched_observation(
    tmp_path, monkeypatch, capsys, state, reason, code,
):
    config, evidence = (tmp_path / s for s in ("config", "observation"))
    binding = _config(config)
    calls = []

    def client(*args):
        calls.append(args)
        return object()

    def observe(client, **pins):
        assert pins == {
            "repository_id": 12, "head_sha": "a" * 40, "branch": "main", "workflow_id": 13,
            "run_id": 14, "attempt": 1,
        }
        return SimpleNamespace(as_dict=lambda: {
            **pins, "source": "github_actions", "state": state, "reason": reason,
            "publish_authorized": False, "private_data": "not-in-output",
        })

    monkeypatch.setitem(sys.modules, "mandor.sandbox_github", SimpleNamespace(SandboxGitHub=client, SandboxGitHubError=_BackendError))
    monkeypatch.setitem(sys.modules, "mandor.sandbox_actions", SimpleNamespace(observe_run=observe, ObservationError=_BackendError))
    assert _observe(config, evidence, "--allow-network") == code
    assert calls == [("sample-org", "demo", 12, "a" * 40)]
    report = validate_observation(read_json(evidence))
    assert report["state"] == state and report["project_id"] == binding["project_id"]
    assert report["publish_authorized"] is False and report["release_authorized"] is False
    assert stat.S_IMODE(evidence.stat().st_mode) == 0o600
    assert "not-in-output" not in evidence.read_text() + capsys.readouterr().out
    assert _observe(config, evidence, "--allow-network") == 1
    assert len(calls) == 1
    for mutation in ({"run_id": True}, {"publish_authorized": 0}, {"reason": "other"},
                     {"unexpected": "value"}, {"workflow_path": "other"}):
        with pytest.raises(ValueError):
            validate_observation({**report, **mutation})


def test_provider_error_does_not_expose_raw_message_or_fake_success(tmp_path, monkeypatch, capsys):
    config, evidence = (tmp_path / s for s in ("config", "report"))
    _config(config)

    def client(*args):
        raise RuntimeError("sensitive-private-credential-marker")

    monkeypatch.setitem(sys.modules, "mandor.sandbox_github", SimpleNamespace(SandboxGitHub=client, SandboxGitHubError=_BackendError))
    monkeypatch.setitem(sys.modules, "mandor.sandbox_actions", SimpleNamespace(observe_run=None, ObservationError=_BackendError))
    assert _observe(config, evidence, "--allow-network") == 1
    observed = capsys.readouterr()
    assert not observed.out and "sensitive-private" not in observed.err
    assert not evidence.exists()


def test_destination_symlink_is_not_followed(tmp_path):
    config = tmp_path / "config"
    target = tmp_path / "sentinel"
    target.write_text("keep")
    config.symlink_to(target)
    assert cli.main(["sandbox", "init", "--config", str(config)]) == 1
    assert target.read_text() == "keep" and config.is_symlink()

@pytest.mark.parametrize(("code", "expected"), [
    ("access_denied", "access_denied"), ("run_identity_mismatch", "run_identity_mismatch"),
    ("rate_limited", "rate_limited"), ("private-marker", "provider_error"),
])
def test_only_validated_backend_codes_reach_user(tmp_path, monkeypatch, capsys, code, expected):
    config, evidence = (tmp_path / s for s in ("config", "evidence"))
    _config(config)

    def client(*args):
        raise _BackendError(code)

    monkeypatch.setitem(sys.modules, "mandor.sandbox_github",
                        SimpleNamespace(SandboxGitHub=client, SandboxGitHubError=_BackendError))
    monkeypatch.setitem(sys.modules, "mandor.sandbox_actions",
                        SimpleNamespace(observe_run=None, ObservationError=_BackendError))
    assert _observe(config, evidence, "--allow-network") == 1
    assert capsys.readouterr().err == f"mandor: sandbox read denied: {expected}\n"
    assert not evidence.exists()
