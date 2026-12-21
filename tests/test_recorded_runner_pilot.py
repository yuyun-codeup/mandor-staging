import json
import socket
import subprocess
import sys
from dataclasses import replace

import pytest

from mandor_lab import recorded_runner_pilot as integrated
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.runners import pilot
from mandor_lab.runners.managed import ManagedProcessRunner
from mandor_lab.storage.sqlite import SQLiteStore


def test_owner_cli_reports_only_aggregate_results():
    run = subprocess.run(
        [sys.executable, "-m", "mandor_lab.recorded_runner_pilot"],
        text=True, capture_output=True, check=True,
    )
    assert run.stderr == ""
    report = json.loads(run.stdout)
    assert report["evidence"] == "synthetic-only" and report["publish_authorized"] is False
    assert report["cases"]["verified"] == {
        "state": "reconciled", "source_binding_verified": True, "recorded_reads": 3, "scm_writes": 0,
        "attempts": 1, "accepted_launches": 1, "unique_deliveries": 2,
        "ambiguous_state": "unknown", "final_state": "succeeded",
    }
    assert all(
        result["attempts"] == result["accepted_launches"] == 0
        for case, result in report["cases"].items() if case != "verified"
    )
    assert integrated._TOKEN_REFERENCE not in run.stdout and integrated._REPOSITORY not in run.stdout
    assert integrated._REVIEWED not in run.stdout and "Synthetic source task" not in run.stdout


def test_actual_runner_request_consumes_the_same_pin_persisted_on_the_run(tmp_path, monkeypatch):
    requests = []
    launch = ManagedProcessRunner.launch

    def capture(self, request, **kwargs):
        requests.append(request)
        return launch(self, request, **kwargs)

    monkeypatch.setattr(ManagedProcessRunner, "launch", capture)
    path = tmp_path / "integrated.sqlite"
    result = integrated._run_case(path, "verified")
    assert result["accepted_launches"] == len(requests) == 1
    request = requests[0]
    with SQLiteStore.open(path) as store, store.transaction() as con:
        run = con.execute("SELECT * FROM runs").fetchone()
        row = con.execute(
            "SELECT source_json FROM fixture_runner_source_pins WHERE project_id = ? AND run_id = ?",
            (run["project_id"], run["run_id"]),
        ).fetchone()
        source = json.loads(row["source_json"])
        task = con.execute("SELECT title FROM tasks WHERE task_id = ?", (run["task_id"],)).fetchone()
        assert task["title"] == "Synthetic source task"
        assert source["task_id"] == run["task_id"] == "fixture-issue-42"
        assert source["config_revision_id"] == run["config_revision_id"]
        assert con.execute("SELECT count(*) FROM fixture_runner_acceptances").fetchone()[0] == 1
    assert request.metadata == {
        "fixture_project_id": source["project_id"], "fixture_task_id": source["task_id"],
        "fixture_config_revision": source["config_revision_id"],
        "fixture_config_version": str(source["config_version"]),
        "fixture_repository_id": str(source["repository_id"]),
        "fixture_repository_alias": source["repository_alias"],
        "fixture_ref": source["ref"], "fixture_reviewed_head": source["head"],
        "fixture_issue_number": str(source["issue_number"]),
    }
    assert source["head"] == integrated._REVIEWED
    assert request.command == ("fixture-no-exec",)
    assert integrated._TOKEN_REFERENCE not in str(request.metadata)


@pytest.mark.parametrize("case", [case for case, reason in integrated._CASES.items() if reason is not None])
def test_failed_preflight_never_creates_a_run_or_calls_launch(case, tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Blocked recorded preflight reached runner launch")

    monkeypatch.setattr(ManagedProcessRunner, "launch", unexpected)
    path = tmp_path / "blocked.sqlite"
    assert integrated._run_case(path, case) == {
        "state": "blocked", "reason_code": integrated._CASES[case], "attempts": 0, "accepted_launches": 0,
    }
    assert not path.exists()


@pytest.mark.parametrize(
    "change", ["different-head", "missing-pin", "unscoped", "task-drift", "downgraded-default-revision"]
)
def test_durable_pin_mismatch_is_rejected_after_reopening(tmp_path, change):
    pin, title = integrated._validated_source(integrated._cassette("verified"))
    scope = pilot._Scope(project=pin.project_id, pr=pin.issue_number)
    path = tmp_path / "pin.sqlite"
    with SQLiteStore.open(path) as store:
        pilot._seed(store, scope, source_pin=pin, task_title=title)
        runner = ManagedProcessRunner(runner_id=pilot._RUNNER_ID)
        pilot._FixturePilot(store, runner, scope, source_pin=pin).schedule()
        assert not runner.snapshot()
    with SQLiteStore.open(path) as store:
        if change == "different-head":
            pin = replace(pin, head="b" * 40)
        elif change == "unscoped":
            pin = None
        elif change == "missing-pin":
            with store.transaction() as con:
                con.execute("DELETE FROM fixture_runner_source_pins")
        elif change == "task-drift":
            with store.transaction() as con:
                con.execute("UPDATE tasks SET title = 'Different synthetic task'")
        elif change == "downgraded-default-revision":
            with store.transaction() as con:
                con.execute("DELETE FROM fixture_runner_source_pins")
                con.execute("UPDATE runs SET config_revision_id = 'default'")
            pin = None
        runner = ManagedProcessRunner(runner_id=pilot._RUNNER_ID)
        with pytest.raises(DomainError) as denied:
            pilot._FixturePilot(store, runner, scope, source_pin=pin)
        assert denied.value.code is ErrorCode.CONFLICT
        assert not runner.snapshot()


def test_nonrecorded_transport_never_receives_a_request():
    class TransportSpy:
        def send(self, request):
            pytest.fail("An unknown transport received a request")

    with pytest.raises(integrated._PreflightBlocked, match="recorded_transport_required"):
        integrated._validated_source(TransportSpy())


def test_suite_needs_no_real_io_or_commands(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Fixture attempted network or a process")

    monkeypatch.setattr(socket, "socket", unexpected)
    monkeypatch.setattr(subprocess, "Popen", unexpected)
    assert integrated.run_integrated_pilot()["cases"]["verified"]["accepted_launches"] == 1
