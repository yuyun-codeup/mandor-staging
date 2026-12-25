"""Emit bounded local queue metrics and a pure scale decision.

This command never opens a provider connection and never emits staging or
release evidence. It is intended for GitHub Actions and disposable CI runs.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from mandor.benchmarks import BenchmarkConfig, SQLiteContentionBenchmark
from mandor.queue_metrics import QueueMeasurement, QueueMeasurementReport
from mandor.scale_decision import ScaleDecisionEvaluator, ScaleWindow

_SHA = re.compile(r"^[0-9a-f]{40}$")


def _load_windows(path: Path) -> tuple[ScaleWindow, ...]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if set(raw) != {"schema_version", "previous", "current"} or raw["schema_version"] != 1:
        raise ValueError("invalid windows envelope")
    return tuple(
        ScaleWindow(
            series=item["series"],
            ordinal=item["ordinal"],
            operations=item["operations"],
            busy_errors=item["busy_errors"],
            p95_ms=item["p95_us"] / 1000,
            p99_ms=item["p99_us"] / 1000,
            duplicate_mutation=item["duplicate_mutation"],
            unresolved_unknown=item["unresolved_unknown"],
            unbounded_wal=item["unbounded_wal"],
            failed_checkpoint=item["failed_checkpoint"],
        )
        for item in (raw["previous"], raw["current"])
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument(
        "--windows",
        type=Path,
        default=Path(__file__).resolve().parent / "fixtures" / "sqlite-windows.v1.json",
    )
    args = parser.parse_args()
    if not _SHA.fullmatch(args.commit_sha):
        parser.error("expected a full checkout SHA")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", args.run_id):
        parser.error("expected a numeric run ID")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", args.run_attempt):
        parser.error("expected a numeric run attempt")
    windows = _load_windows(args.windows)
    benchmark = SQLiteContentionBenchmark().run(
        BenchmarkConfig(
            workers=2,
            operations_per_worker=3,
            run_id=args.run_id,
            commit_sha=args.commit_sha,
        )
    )
    measurement = QueueMeasurement(
        run_id=args.run_id,
        commit_sha=args.commit_sha,
        queue_latency_ms=benchmark.queue_latency_ms / benchmark.operations,
        event_rate_per_second=benchmark.event_rate_per_second,
        artifact_throughput_bytes_per_second=benchmark.artifact_throughput_bytes_per_second,
        quota_pressure=0.0,
        operations=benchmark.operations,
        busy_errors=benchmark.lock_conflicts,
        p95_ms=0.0,
        p99_ms=0.0,
    )
    report = QueueMeasurementReport.from_samples((measurement,))
    decision = ScaleDecisionEvaluator().evaluate(windows)
    print(
        json.dumps(
            {
                "schema_version": 1,
                "evidence_class": report.evidence_class,
                "not_staging_evidence": True,
                "measurement": report.safe_dict(),
                "scale_decision": decision.safe_dict(),
                "benchmark": benchmark.safe_dict(),
                "limitations": "Synthetic/local CI only; no staging SLO or release authorization.",
            },
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
