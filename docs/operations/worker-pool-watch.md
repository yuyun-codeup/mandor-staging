# Durable worker-pool watch

Issue #194 adds a durable, provider-neutral coordinator loop for assigning
whole issues to workers. It is a bounded library and CLI fixture, not a daemon.
It uses SQLite transactions and never calls GitHub, a provider, a runner, or a
production target.

## Invariants

- A worker has an opaque ID, project scope, role, capability set, heartbeat,
  lease ID, lease epoch, and durable status.
- A task is a whole issue. It is assigned once, atomically, to one worker.
  Ordering is deterministic: priority descending, creation time ascending, then
  task ID ascending.
- Dependencies must be succeeded in the same project before a task is ready.
  A capability or project mismatch fails closed with a stable reason code and an
  audit record.
- A live lease cannot be stolen. An expired task lease is requeued at most
  once per recovery pass; an exhausted retry becomes blocked.
- Unknown is observe/reconcile only. The coordinator must call
  reconcile_unknown with a trusted outcome; the watch loop never guesses.
- Successful completion returns an atomic next assignment when a dependency-ready
  whole issue exists. The coordinator can also call watch to fill idle
  workers in one SQLite transaction.
- Reports are bounded and redact titles matching secret-like words. They carry
  evidence_class=automated-local, not_staging_evidence=true,
  provider_authorized=false, and release_authorized=false.

## Local/fake smoke

~~~sh
uv run --locked python -m mandor.worker_pool --seed-five-workers
uv run --locked pytest tests/test_worker_pool.py
uv run --locked ruff check src/mandor/worker_pool.py tests/test_worker_pool.py
~~~

The seed creates five implementation workers plus the QA sentinel, a small
dependency graph, and synthetic assignments. It is safe to run against
:memory: (the default) or a new disposable SQLite path:

~~~sh
uv run --locked python -m mandor.worker_pool \
  --database /tmp/mandor-worker-pool.sqlite \
  --project fixture-project \
  --seed-five-workers
~~~

A restart opens the same database and calls resume_worker after
expire_leases; it does not bypass a lease or reuse an old fence.

## Coordinator and QA workflow

1. Coordinator creates each issue as one complete feature with dependencies,
   required capabilities, priority, and bounded retry policy.
2. Worker registers and heartbeats under its project lease.
3. watch claims only dependency-ready work for idle workers. Workers can
   call start_task, then complete(..., succeeded).
4. A retryable failure calls requeue; a permanent blocker records blocked.
   An ambiguous result records unknown and stops automatic assignment until
   QA/coordinator reconciliation.
5. QA reviews the watch report, regression evidence, and audit reasons at the
   feature or milestone boundary. The report is synthetic/local evidence only.
6. Merge queue and real staging/provider rehearsal remain separate human and
   environment gates. No local fixture authorizes a release.

This allows safe local/fake slices to keep moving without inventing staging
evidence or leaving workers idle.
