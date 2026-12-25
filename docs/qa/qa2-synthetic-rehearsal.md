# QA-2 synthetic rehearsal runner and handoff

Status: **automated-local / HOLD**. This packet is intentionally not staging
evidence and never authorizes readiness, merge, publish, release, or deployment.

## Run

Use the locked environment from a clean checkout:

~~~bash
uv sync --locked --python 3.11
uv run --locked python -m mandor.qa2 --format json
uv run --locked pytest tests/test_qa2.py
uv run --locked ruff check src/mandor/qa2.py tests/test_qa2.py
~~~

The command is provider-disabled and deterministic. It emits a bounded JSON or
Markdown packet for SR-001 through SR-016. By default operator and reviewer are
omitted, so validation remains HOLD. Supplying those opaque identifiers still
leaves the result HOLD because this is synthetic evidence and the external
handoff is not complete.

## Scenario registry

| Range | Coverage |
| --- | --- |
| SR-001--SR-003 | secret-reference, callback redaction, and workspace containment |
| SR-004--SR-005 | callback replay, ordering, and monotonic terminal state |
| SR-006--SR-007 | project isolation and capability denial |
| SR-008--SR-010 | UNKNOWN/reconciliation, lease fencing, outbox/dead-letter |
| SR-011--SR-012 | artifact digest and reviewed/target head drift |
| SR-013--SR-014 | isolated restore and reference-only key rotation |
| SR-015 | bounded SQLite contention and recovery aggregates |
| SR-016 | emergency publish brake and audit preconditions |

Each scenario includes typed precondition, fault injection, expected safe state,
recovery/idempotency assertion, audit requirement, evidence class, stop
condition, and resume condition. Replaying a scenario returns the same result
and never invokes an adapter.

## Packet guarantees

- evidence_class=automated-local and not_staging_evidence=true.
- Exact commit SHA, bounded run ID, command digest, config digest, aggregate
  metrics, audit identifiers, expected/observed state, residual risk, and
  blocker are present.
- Raw secrets, provider/account identifiers, local paths, and unbounded output
  are rejected or omitted.
- readiness_authorized, publish_authorized, and release_authorized are always
  false.
- Missing operator/reviewer, malformed fields, duplicate scenarios, duplicate
  audit IDs, cross-project evidence, or conflicting evidence remains HOLD.

The synthetic artifact is suitable for regression and implementation progress.
It is not a substitute for an independently reviewed staging record.

## Exact external handoff to #12 and #53

The operator must run a separate, authorized rehearsal against an isolated
staging target and attach evidence to issues #12 and #53. The synthetic packet
does not claim any of the following:

1. frozen candidate SHA and config revision with a named operator and independent
   reviewer;
2. isolated backup/restore with schema, integrity, row-count, and artifact
   digest checks;
3. reference-only dummy key rotation and rollback without touching key values;
4. contention windows for N=1,2,4,8,16 writers with restart and lease-expiry
   recovery, including aggregate lock/error/latency metrics;
5. SLO and retention measurements, rollback/failure drill, and owner closeout;
6. two-person GO/NO-GO on the exact artifact, target, and window.

Until those records exist, #12/#53 stay staging-pending and release remains
HOLD. The CI workflow uploads only the bounded synthetic artifact; it does not
contact a provider, use credentials, mutate staging, or perform a deployment.
