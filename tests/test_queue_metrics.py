from mandor.queue_metrics import (
    QueueMeasurement,
    QueueMeasurementReport,
)


SHA = "a" * 40


def test_report_is_aggregate_and_redacted():
    sample = QueueMeasurement(
        run_id="run-1",
        commit_sha=SHA,
        queue_latency_ms=2.5,
        event_rate_per_second=10,
        artifact_throughput_bytes_per_second=100,
        quota_pressure=0.25,
        operations=10,
        busy_errors=1,
        p95_ms=4,
        p99_ms=8,
    )
    report = QueueMeasurementReport.from_samples((sample,))
    data = report.safe_dict()
    assert data["not_staging_evidence"] is True
    assert data["raw_payloads_included"] is False
    assert data["secrets_included"] is False
    assert data["busy_rate"] == 0.1
    assert len(report.fingerprint()) == 64
