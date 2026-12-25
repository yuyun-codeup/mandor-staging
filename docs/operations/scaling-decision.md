# Scaling decision and queue backpressure

This document describes the complete local/fake implementation for issue #34.
It does **not** turn a GitHub Actions run into a staging SLO measurement, and it
never authorizes release, provider access, or a PostgreSQL migration.

## Queue admission

QueueCapacityPolicy is project-scoped and evaluated inside an
SQLiteStore.transaction(immediate=True) transaction. It checks pending, retry,
and unknown queue depth plus leased in-flight jobs. When a limit would be
exceeded it returns a stable queue_capacity_exceeded or
queue_in_flight_exceeded reason and does not invoke the mutation callback.
Consequently rejected admission creates no attempt, job, outbox event, or
success audit record. The callback receives the same transaction only after
admission succeeds.

## Measurements

QueueMeasurementReport emits aggregate queue latency, event rate, artifact
throughput, quota pressure, operation counts, busy rate, and p95/p99 latency.
Its output is bounded, redacted, and includes evidence_class plus
not_staging_evidence=true. It contains no raw payload, path, secret, or DSN.

Run it in a clean checkout with:

~~~sh
uv sync --locked
uv run --locked python tools/scale_measurement_report.py   --commit-sha "$(git rev-parse HEAD)" --run-id "$GITHUB_RUN_ID"   --run-attempt "$GITHUB_RUN_ATTEMPT"
uv run --locked ruff check .
uv run --locked python -m pytest tests/test_queue_capacity.py   tests/test_queue_metrics.py tests/test_scale_decision.py   tests/test_postgres_simulation.py
~~~

## Scale evaluator

ScaleDecisionEvaluator returns one of:

- continue_sqlite: complete consecutive windows are below thresholds;
- investigate_postgres: two consecutive windows breach busy >= 0.1%,
  p95 >= 250 ms, or p99 >= 1 s, or observe duplicate mutation, unresolved
  UNKNOWN, unbounded WAL, or failed checkpoint;
- hold_missing_evidence: a window is missing, series changes, or ordinals
  have a gap.

The evaluator always returns release_authorized=false and
scale_authorized=false. A local fixture can inform what to measure, but cannot
supply the operator and independent reviewer evidence required by #12/#53.

## PostgreSQL simulation

DualWriteSimulator compares canonical JSON digests in two in-memory replicas.
A mismatch restores both snapshots and raises DualWriteMismatch. There is no
DSN, network, credential, migration, or live PostgreSQL operation.
