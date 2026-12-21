"""Emit aggregate-only evidence from a disposable, scripted SQLite lock rehearsal."""

from __future__ import annotations

import argparse
import json
import re

from mandor_lab.benchmarks import BenchmarkConfig, SQLiteContentionBenchmark


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit_sha):
        parser.error("expected a full checkout SHA")
    if not all(re.fullmatch(r"[1-9][0-9]{0,19}", n) for n in (args.run_id, args.run_attempt)):
        parser.error("expected a numeric Actions run ID and attempt")

    settings = BenchmarkConfig(
        workers=2,
        operations_per_worker=3,
        artifact_bytes_per_operation=64,
        run_id=args.run_id,
        commit_sha=args.commit_sha,
    )
    report = SQLiteContentionBenchmark().run(settings)
    # These counts are deterministic by construction; timings are never a pass/fail gate.
    counts = (report.successful_writes, report.lock_conflicts, report.retries)
    if counts != (settings.operations,) * 3:
        raise RuntimeError("scripted conflicts did not each recover exactly once")
    output = {
        "schema_version": 1,
        "evidence_class": "automated-local",
        "not_staging_evidence": True,
        "method": "serial synthetic writer pairs, one forced lock conflict per operation",
        "timing_note": "cumulative timings; artifact bytes represent a model, not object-store I/O",
        "run_attempt": int(args.run_attempt),
        "config": {
            "workers": settings.workers,
            "operations_per_worker": settings.operations_per_worker,
            "artifact_bytes_per_operation": settings.artifact_bytes_per_operation,
        },
        "aggregate": report.safe_dict(),
    }
    print(json.dumps(output, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
