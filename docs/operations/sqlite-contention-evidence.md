# SQLite contention measurement protocol

Status: **measurement pending staging rehearsal**. This document intentionally
does not claim a production scale result. The current SQLite foundation uses WAL,
busy timeout, and short explicit transactions. A scale decision must use observed
data rather than a guessed threshold.

## Reproducible rehearsal

Run from an isolated staging checkout with no provider/network dependency:

1. Prepare a disposable SQLite database and create one project with representative
   task/run/attempt/job/outbox rows.
2. Start N writer workers (N = 1, 2, 4, 8, 16) that each execute the same
   command mix for a fixed 5-minute window:
   - short immediate transaction inserting/updating a task or job;
   - idempotency replay;
   - outbox insert;
   - read-model query.
3. Record for every operation: start/end timestamp, transaction duration,
   lock/busy error, retry count, project scope, and correlation ID.
4. Restart one worker during the window, expire a lease, and run recovery scan.
   Record recovery latency and whether any duplicate mutation occurs.
5. Export only aggregate evidence: operation count, p50/p95/p99 latency,
   contention error rate, retry rate, WAL/database size, recovery completion, and
   test commit SHA. Do not export payloads, prompts, or secrets.

## Decision thresholds (provisional)

| Signal | Continue SQLite | Trigger ADR/scale investigation |
| --- | --- | --- |
| Write lock/busy errors | < 0.1% | >= 0.1% for two windows |
| Transaction p95 | < 250 ms | >= 250 ms for two windows |
| Transaction p99 | < 1 s | >= 1 s |
| Recovery completion | 100% in < 15 min | any duplicate mutation or unresolved UNKNOWN |
| WAL growth | within retention/backup budget | unbounded growth or failed checkpoint |

A threshold breach opens an ADR and compares bounded SQLite tuning (batching,
transaction shortening, queue backpressure, checkpoint policy) against a
PostgreSQL migration. PostgreSQL is not introduced merely because it exists;
migration requires measured evidence, schema compatibility, backup/restore
rehearsal, and an owner.

## Evidence record template

- Run ID / commit SHA:
- Date window / operator:
- SQLite version / journal mode / busy timeout:
- Worker counts and command mix:
- p50 / p95 / p99 transaction latency:
- lock/busy errors and retry rate:
- recovery latency / duplicate-mutation check:
- WAL/database size and backup verification:
- Decision and ADR link:
- Reviewer:

Until this template is filled with staging data, production readiness remains
blocked even if local CI is green.
