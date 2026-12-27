"""Verify the actual bounded local process plus restart and isolation guarantees."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from mandor.runners import owner_process as runner


@pytest.fixture
def args(tmp_path):
    source = tmp_path / "sample.bin"
    source.write_bytes(b"acceptance document\n")
    return {
        "state_dir": tmp_path / "private-state", "project": "project-a", "key": "once",
        "input_file": source, "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }


def test_real_child_isolated_no_shell_or_output(args, monkeypatch):
    actual = subprocess.Popen
    seen = []

    def spy(argv, **kwargs):
        assert argv[:5] == [sys.executable, "-I", "-S", "-B", "-c"]
        assert argv[5:] == [runner._JOB, args["sha256"]]
        assert kwargs["env"] == {}
        assert kwargs["shell"] is False and kwargs["close_fds"] is True
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        proc = actual(argv, **kwargs)
        seen.append(proc.pid)
        return proc

    monkeypatch.setenv("UNRELATED_TEST_SECRET", "never-in-child")
    monkeypatch.setattr(subprocess, "Popen", spy)
    one = runner.run_check(**args)
    assert seen == [one["child_pid"]]
    assert one["child_pid"] > 0 and one["child_pid"] != os.getpid()
    assert one["exit_code"] == 0 and one["state"] == "succeeded"
    assert not one["provider_live"] and not one["publish_authorized"]
    args["input_file"].unlink()
    two = runner.run_check(**args)
    assert two == {**one, "replayed": True}
    assert len(seen) == 1


def test_mismatch_and_idempotency_scope(args):
    mismatch = runner.run_check(**{**args, "sha256": "0" * 64})
    assert mismatch["state"] == "failed" and mismatch["reason"] == "digest_mismatch"
    assert mismatch["exit_code"] == 2
    with pytest.raises(runner.ProcessError, match="idempotency_conflict"):
        runner.run_check(**args)
    assert runner.run_check(**{**args, "project": "project-b"})["state"] == "succeeded"


def test_interrupted_attempt_cannot_relaunch(args, monkeypatch):
    class LostParent(Exception):
        pass

    def lost(*_):
        raise LostParent

    monkeypatch.setattr(runner, "_child", lost)
    with pytest.raises(LostParent):
        runner.run_check(**args)
    replay = runner.run_check(**args)
    assert replay["state"] == "unknown" and replay["replayed"]
    assert replay["child_pid"] is None and replay["exit_code"] is None
    with closing(sqlite3.connect(args["state_dir"] / "managed.sqlite")) as con:
        assert con.execute("SELECT phase FROM events").fetchall() == [("claimed",)]


def test_concurrent_claim_starts_one_real_child(args, monkeypatch):
    actual = runner._child
    started, release = Event(), Event()

    def delayed(source, digest):
        started.set()
        assert release.wait(5)
        return actual(source, digest)

    monkeypatch.setattr(runner, "_child", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runner.run_check, **args)
        try:
            assert started.wait(5)
            replay = pool.submit(runner.run_check, **args).result(5)
            assert replay["state"] == "unknown" and replay["replayed"]
        finally:
            release.set()
        assert first.result(5)["state"] == "succeeded"
    with closing(sqlite3.connect(args["state_dir"] / "managed.sqlite")) as con:
        assert con.execute("SELECT phase FROM events ORDER BY phase").fetchall() == [
            ("claimed",), ("finished",),
        ]


def test_real_child_timeout_is_reaped(args, monkeypatch):
    # A fixed slow test child makes deadline handling deterministic under load.
    monkeypatch.setattr(runner, "_JOB", "import time; time.sleep(30)")
    monkeypatch.setattr(runner, "_TIMEOUT", 0.1)
    report = runner.run_check(**args)
    assert report["state"] == "timed_out" and report["child_pid"] > 0
    with pytest.raises(ChildProcessError):
        os.waitpid(report["child_pid"], os.WNOHANG)
    assert runner.run_check(**args)["replayed"]


def test_regular_bounded_input_only_and_no_claim_on_denial(args, tmp_path):
    other = tmp_path / "other"
    other.symlink_to(args["input_file"])
    with pytest.raises(OSError):
        runner.run_check(**{**args, "input_file": other})
    other.unlink()
    other.write_bytes(b"." * (runner._LIMIT + 1))
    with pytest.raises(runner.ProcessError, match="invalid_input_file"):
        runner.run_check(**{**args, "input_file": other})
    assert runner.run_check(**args)["state"] == "succeeded"


def test_private_dedicated_store_only(args, tmp_path):
    state = args["state_dir"]
    state.mkdir()
    state.chmod(0o755)
    with pytest.raises(runner.ProcessError, match="private_state_required"):
        runner.run_check(**args)
    state.chmod(0o700)
    target = tmp_path / "target"
    target.write_bytes(b"unaltered")
    (state / "managed.sqlite").symlink_to(target)
    with pytest.raises(runner.ProcessError, match="unsafe_state_entry"):
        runner.run_check(**args)
    assert target.read_bytes() == b"unaltered"


def test_module_from_real_entrypoint(args):
    cmd = [
        sys.executable, "-m", "mandor.runners.owner_process", "--project", args["project"],
        "--key", args["key"], "--state-dir", str(args["state_dir"]),
        "--input", str(args["input_file"]), "--sha256", args["sha256"],
    ]
    first = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True)
    result = json.loads(first.stdout)
    assert result["state"] == "succeeded" and result["child_pid"] > 0
    replay = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(replay.stdout) == {**result, "replayed": True}


@pytest.mark.parametrize("sql", [
    "UPDATE receipts SET pid=NULL",
    "UPDATE receipts SET reason='untrusted provider text'",
    "UPDATE receipts SET state='unknown'",
    "UPDATE receipts SET exit_code=2",
    "UPDATE receipts SET digest='invalid'",
    "DELETE FROM events WHERE phase='finished'",
])
def test_malformed_historical_receipt_is_not_reported(args, sql):
    assert runner.run_check(**args)["state"] == "succeeded"
    with closing(sqlite3.connect(args["state_dir"] / "managed.sqlite")) as con, con:
        con.execute(sql)
    with pytest.raises(runner.ProcessError, match="^invalid_stored_receipt$"):
        runner.run_check(**args)
