import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mandor_lab import sqlite_contention as driver


def test_short_ci_entrypoint_reports_real_separate_writers_and_recovery():
    result = subprocess.run(
        [sys.executable, "-m", "mandor_lab.sqlite_contention", "--ci"],
        capture_output=True, text=True, check=True,
    )
    assert result.stderr == ""
    report = json.loads(result.stdout)
    assert report["mode"] == "concurrent-disposable-sqlite"
    assert report["evidence"] == "automated-local" and report["passed"] is True
    assert report["operations_per_writer"] == 2
    assert [window["writers"] for window in report["windows"]] == [1, 2, 4, 8, 16]
    for window in report["windows"]:
        n = window["writers"]
        assert window["writer_threads"] == window["writer_connections"] == n
        assert window["logical_operations"] == 6 * n
        assert window["claimed_jobs"] == 2 * n
        assert set(window["persisted_workload_rows"].values()) == {2 * n}
        assert window["duplicate_claims"] == 0 and window["duplicate_or_missing_mutation"] is False
        assert window["lock_busy_events"] >= 0 and window["explicit_retries"] >= 0
        timing = window["latency_ms"]
        assert 0 <= timing["p50"] <= timing["p95"] <= timing["p99"]
        recovery = window["recovery"]
        assert all(recovery[key] is True for key in (
            "expired_job_reclaimed", "expired_attempt_fence_advanced", "stale_worker_denied",
            "dispatch_confirmed", "ack_replayed", "isolated_recovery_project",
        ))
        assert recovery["fake_acceptances"] == recovery["fake_launch_calls"] == 1
        assert recovery["elapsed_ms"] >= 0
    for sensitive in ("fixture-writers", "fixture-recovery", "fixture-attempt", ".sqlite", "payload"):
        assert sensitive not in result.stdout


def test_disposable_files_are_removed_after_success(tmp_path, monkeypatch):
    monkeypatch.setattr(driver.tempfile, "tempdir", str(tmp_path))
    report = driver.run_contention(driver.ContentionConfig((2,), 1, 10))
    assert report["windows"][0]["passed"] is True
    assert list(tmp_path.iterdir()) == []


def _slow_fixture(directory, settings, deadline):
    (Path(directory) / "unfinished-work.sqlite").write_bytes(b"disposable unfinished state")
    (Path(directory) / "report.json.partial").write_text('{"incomplete":')
    time.sleep(15)


def test_watchdog_terminates_slow_process_and_cleans_workdir(tmp_path, monkeypatch):
    monkeypatch.setattr(driver.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(driver, "_isolated_worker", _slow_fixture)
    started = time.monotonic()
    with pytest.raises(driver.RehearsalError, match="^time_budget_exceeded$"):
        driver.run_contention(driver.ContentionConfig((1,), 1, 1))
    assert time.monotonic() - started < 8
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"counts": ()}, {"counts": (3,)}, {"counts": (2, 1)}, {"counts": (2, 2)}, {"counts": (True,)},
        {"operations_per_writer": 0}, {"operations_per_writer": 17}, {"operations_per_writer": True},
        {"timeout_seconds": 0}, {"timeout_seconds": 21}, {"timeout_seconds": 2.0},
    ],
)
def test_unbounded_configuration_cannot_start(kwargs):
    with pytest.raises(ValueError):
        driver.ContentionConfig(**kwargs)


def test_external_database_option_is_denied_before_opening(tmp_path):
    path = tmp_path / "external-sentinel.sqlite"
    path.write_bytes(b"untouched file provided by the caller")
    result = subprocess.run(
        [sys.executable, "-m", "mandor_lab.sqlite_contention", "--database", str(path)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2 and not result.stdout
    assert str(path) not in result.stderr
    assert path.read_bytes() == b"untouched file provided by the caller"


def test_explicit_retry_records_only_busy_locks():
    timing = driver._Timing()
    invocations = 0

    def busy_once():
        nonlocal invocations
        invocations += 1
        if invocations == 1:
            error = sqlite3.OperationalError("synthetic busy case")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return "ok"

    assert driver._cycle(busy_once, timing, time.monotonic() + 3) == "ok"
    assert timing.busy == timing.retried == len(timing.latencies_ns) == 1

    def other_failure():
        error = sqlite3.OperationalError("synthetic I/O case")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        raise error

    with pytest.raises(sqlite3.OperationalError, match="synthetic I/O case"):
        driver._cycle(other_failure, timing, time.monotonic() + 3)
    assert timing.busy == timing.retried == 1


def _broken_report(directory, settings, deadline):
    payload = b'{"incomplete":' if settings.counts == (1,) else b" " * (driver._MAX_REPORT_BYTES + 1)
    (Path(directory) / "report.json").write_bytes(payload)


@pytest.mark.parametrize("writer_count", [1, 2])
def test_partial_or_oversized_report_is_denied_after_exit_and_deleted(tmp_path, monkeypatch, writer_count):
    monkeypatch.setattr(driver.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(driver, "_isolated_worker", _broken_report)
    with pytest.raises(driver.RehearsalError, match="^worker_report_unavailable$"):
        driver.run_contention(driver.ContentionConfig((writer_count,), 1, 10))
    assert list(tmp_path.iterdir()) == []
