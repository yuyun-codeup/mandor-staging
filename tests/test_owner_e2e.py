import json
import socket
import subprocess
import sys
import tempfile

from mandor_lab import owner_e2e

_CASES = (
    "owner_task_to_reviewed_publish",
    "dispatch_retry_and_reconcile",
    "publish_and_artifact_denials",
    "review_binding_denials",
)


def test_owner_entrypoint_runs_every_case():
    run = subprocess.run(
        [sys.executable, "-m", "mandor_lab.owner_e2e"], capture_output=True, text=True, check=True
    )
    assert not run.stderr
    assert json.loads(run.stdout) == {
        "schema_version": 1,
        "evidence": "synthetic-only",
        "passed": True,
        "scenarios": [{"scenario": name, "status": "passed"} for name in _CASES],
    }


def test_owner_pack_needs_no_sockets_or_commands_and_cleans_up(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise AssertionError("Fixture attempted external I/O")

    monkeypatch.setattr(socket, "socket", unavailable)
    monkeypatch.setattr(subprocess, "Popen", unavailable)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first = owner_e2e.run_owner_e2e()
    assert first["passed"]
    assert owner_e2e.run_owner_e2e() == first
    assert list(tmp_path.iterdir()) == []


def test_unexpected_error_sanitized_and_rest_of_pack_still_runs(tmp_path, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic marker that must not appear in evidence")

    monkeypatch.setattr(owner_e2e, "_record_outcome", fail)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["owner_e2e"])
    assert owner_e2e.main() == 1
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert not output.err and "synthetic marker" not in output.out
    assert report["passed"] is False
    assert report["scenarios"] == [
        {"scenario": _CASES[0], "status": "failed", "reason": "unexpected_error"},
        {"scenario": _CASES[1], "status": "passed"},
        {"scenario": _CASES[2], "status": "passed"},
        {"scenario": _CASES[3], "status": "passed"},
    ]
    assert list(tmp_path.iterdir()) == []


def test_unexpected_publish_acceptance_fails_the_denial_case(monkeypatch):
    publish = owner_e2e.FakePublisher.publish

    def unsafe(self, request):
        if not request.approved:
            return None
        return publish(self, request)

    monkeypatch.setattr(owner_e2e.FakePublisher, "publish", unsafe)
    report = owner_e2e.run_owner_e2e()
    assert report["passed"] is False
    assert report["scenarios"][2] == {
        "scenario": _CASES[2], "status": "failed", "reason": "unexpected_acceptance",
    }


def test_cli_rejects_arguments_without_echoing_them():
    run = subprocess.run(
        [sys.executable, "-m", "mandor_lab.owner_e2e", "private-fixture-example"],
        capture_output=True, text=True, check=False,
    )
    assert run.returncode == 2
    assert not run.stdout and run.stderr == "This fixture command accepts no arguments.\n"

def test_review_evidence_failures_do_not_call_fake_publisher(tmp_path, monkeypatch):
    def unexpected_publish(*args, **kwargs):
        raise AssertionError("Invalid fixture evidence reached fake SCM")

    monkeypatch.setattr(owner_e2e.FakePublisher, "publish", unexpected_publish)
    owner_e2e._review_binding_denials(tmp_path)
