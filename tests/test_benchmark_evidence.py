import json
import subprocess
import sys
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[1] / "tools" / "sqlite_benchmark_evidence.py"
SHA = "ab" * 20


def invoke(sha: str, run_id: str, attempt: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, str(ENTRY),
            "--commit-sha", sha, "--run-id", run_id, "--run-attempt", attempt,
        ],
        capture_output=True, text=True, check=False, timeout=15,
    )


def test_fixture_evidence_entrypoint() -> None:
    call = invoke(SHA, "123", "1")
    assert call.returncode == 0, call.stderr
    data = json.loads(call.stdout)
    assert data["evidence_class"] == "automated-local" and data["not_staging_evidence"] is True
    assert data["run_attempt"] == 1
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
