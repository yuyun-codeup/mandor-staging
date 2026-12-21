from __future__ import annotations

import pytest

from mandor_lab.benchmarks import BenchmarkConfig, SQLiteContentionBenchmark


def test_benchmark_reports_bounded_local_contention() -> None:
    config = BenchmarkConfig(
        workers=2,
        operations_per_worker=3,
        artifact_bytes_per_operation=64,
        run_id="qa-local-75",
        commit_sha="abc123",
    )
    report = SQLiteContentionBenchmark().run(config)

    assert report.mode == "local/fake"
    assert report.evidence_class == "automated-local"
    assert report.operations == 6
    assert report.successful_writes == 6
    assert report.lock_conflicts == 6
    assert report.retries == 6
    assert report.artifact_bytes == 384
    assert report.elapsed_ms >= 0
    assert report.queue_latency_ms >= 0
    assert report.recovery_time_ms >= 0
    assert report.event_rate_per_second > 0
    assert report.artifact_throughput_bytes_per_second > 0


def test_safe_dict_contains_only_aggregate_fields() -> None:
    report = SQLiteContentionBenchmark().run(
        BenchmarkConfig(workers=1, operations_per_worker=1, run_id="safe", commit_sha="sha")
    )

    safe = report.safe_dict()

    assert safe["run_id"] == "safe"
    assert safe["commit_sha"] == "sha"
    assert "payload" not in safe
    assert "secret" not in safe
    assert safe["evidence_class"] == "automated-local"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workers", 0),
        ("operations_per_worker", 0),
        ("artifact_bytes_per_operation", -1),
        ("run_id", ""),
        ("commit_sha", ""),
    ],
)
def test_benchmark_config_rejects_unbounded_or_missing_values(field: str, value: object) -> None:
    values = {
        "workers": 2,
        "operations_per_worker": 2,
        "artifact_bytes_per_operation": 128,
        "run_id": "run",
        "commit_sha": "sha",
    }
    values[field] = value
    with pytest.raises(ValueError):
        BenchmarkConfig(**values)
