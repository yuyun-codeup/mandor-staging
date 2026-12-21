"""Report a scripted SQLite rehearsal and independently classified synthetic windows."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from mandor_lab.benchmarks import BenchmarkConfig, SQLiteContentionBenchmark
from mandor_lab.fixture_window_signals import FixtureWindow, classify_fixture_pair

DEFAULT_WINDOWS = Path(__file__).resolve().parent / "fixtures" / "sqlite-windows.v1.json"


def _unique_object(items: list[tuple[str, object]]) -> dict:
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("duplicate fixture field")
    return data


def _window(value: object) -> FixtureWindow | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("expected a synthetic window object or null")
    return FixtureWindow(**value)


def classify_file(path: Path) -> dict:
    with path.open("rb") as source:
        raw = source.read(16_385)
    if len(raw) > 16_384:
        raise ValueError("oversize fixture")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or set(data) != {"schema_version", "previous", "current"}:
        raise ValueError("invalid fixture envelope")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("invalid fixture version")
    result = classify_fixture_pair(_window(data["previous"]), _window(data["current"]))
    return {
        "source": "explicit-synthetic-window-pair",
        "evidence_class": result.evidence_class,
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "history": result.history,
        "signals": list(result.signals),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--windows", type=Path, default=DEFAULT_WINDOWS)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit_sha):
        parser.error("expected a full checkout SHA")
    if not all(re.fullmatch(r"[1-9][0-9]{0,19}", n) for n in (args.run_id, args.run_attempt)):
        parser.error("expected a numeric Actions run ID and attempt")

    try:
        windows = classify_file(args.windows)
    except (OSError, ValueError, TypeError, RecursionError):
        parser.error("invalid synthetic window fixture; no report emitted")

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
        "schema_version": 2,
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
        "synthetic_windows": windows,
        "limitations": "No staging measurements, production readiness or scaling decision.",
    }
    print(json.dumps(output, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
