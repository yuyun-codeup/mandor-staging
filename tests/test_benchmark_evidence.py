import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[1] / "tools" / "sqlite_benchmark_evidence.py"
WINDOWS = ENTRY.parent / "fixtures" / "sqlite-windows.v1.json"
SHA = "ab" * 20


def invoke(sha: str, run_id: str, attempt: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, str(ENTRY),
            "--commit-sha", sha, "--run-id", run_id, "--run-attempt", attempt, *extra,
        ],
        capture_output=True, text=True, check=False, timeout=15,
    )


def test_fixture_evidence_entrypoint() -> None:
    call = invoke(SHA, "123", "1")
    assert call.returncode == 0, call.stderr
    data = json.loads(call.stdout)
    assert data["evidence_class"] == "automated-local" and data["not_staging_evidence"] is True
    assert data["run_attempt"] == 1 and data["schema_version"] == 2
    assert data["synthetic_windows"] == {
        "source": "explicit-synthetic-window-pair",
        "evidence_class": "synthetic-only",
        "input_sha256": hashlib.sha256(WINDOWS.read_bytes()).hexdigest(),
        "history": "consecutive",
        "signals": ["busy_at_least_0_1_percent_twice", "p95_at_least_250ms_twice"],
    }
    assert data["config"] == {
        "workers": 2, "operations_per_worker": 3, "artifact_bytes_per_operation": 64,
    }
    aggregate = data["aggregate"]
    assert aggregate["commit_sha"] == SHA and aggregate["run_id"] == "123"
    assert aggregate["operations"] == aggregate["successful_writes"] == 6
    assert aggregate["retries"] == aggregate["lock_conflicts"] == 6
    assert set(aggregate) == {
        "mode", "evidence_class", "run_id", "commit_sha", "operations",
        "successful_writes", "lock_conflicts", "retries", "elapsed_ms",
        "queue_latency_ms", "recovery_time_ms", "artifact_bytes",
        "event_rate_per_second", "artifact_throughput_bytes_per_second",
    }


@pytest.mark.parametrize(
    ("sha", "run_id", "attempt"),
    [("short", "123", "1"), (SHA, "arbitrary-text", "1"), (SHA, "123", "0")],
)
def test_invalid_metadata_does_not_emit_evidence(sha: str, run_id: str, attempt: str) -> None:
    call = invoke(sha, run_id, attempt)
    assert call.returncode != 0
    assert call.stdout == ""


@pytest.mark.parametrize(
    ("change", "history", "signals"),
    [
        ("missing_previous", "missing_previous", ["p99_at_least_1s"]),
        ("missing_current", "missing_current", []),
        ("gap", "nonconsecutive", []),
        ("other_series", "different_series", []),
        ("below_threshold", "consecutive", []),
    ],
)
def test_independent_window_inputs(tmp_path, change, history, signals):
    data = json.loads(WINDOWS.read_bytes())
    if change == "missing_previous":
        data["previous"] = None
        data["current"]["p99_us"] = 1_000_000
    elif change == "missing_current":
        data["current"] = None
    elif change == "gap":
        data["current"]["ordinal"] += 1
    elif change == "other_series":
        data["current"]["series"] = "different-writers"
    else:
        data["previous"].update(busy_errors=0, p95_us=249_999)
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(data))
    call = invoke(SHA, "123", "2", "--windows", str(path))
    assert call.returncode == 0, call.stderr
    report = json.loads(call.stdout)
    assert report["aggregate"]["lock_conflicts"] == 6
    assert report["synthetic_windows"]["history"] == history
    assert report["synthetic_windows"]["signals"] == signals


@pytest.mark.parametrize(
    "payload",
    [
        None, b"{", b"[]", b'{"schema_version":1,"previous":null}',
        b'{"schema_version":true,"previous":null,"current":null}',
        b'{"schema_version":1,"previous":null,"current":null,"current":null}',
        b'{"schema_version":1,"previous":null,"current":{}}',
        b" " * 16_385,
        WINDOWS.read_bytes().replace(b'"busy_errors": 1', b'"busy_errors": true'),
    ],
)
def test_missing_or_malformed_file_emits_no_report(tmp_path, payload):
    path = tmp_path / "bad.json"
    if payload is not None:
        path.write_bytes(payload)
    call = invoke(SHA, "123", "2", "--windows", str(path))
    assert call.returncode != 0
    assert not call.stdout
    assert "invalid synthetic window fixture" in call.stderr
