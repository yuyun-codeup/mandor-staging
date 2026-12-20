# QA-1 foundation milestone evidence

Status: evidence candidate untuk review koordinator; dokumen ini tidak mengaktifkan
provider, transport, UI, credential, atau production side effect.

- Fixture branch: \`qa/issue-7-foundation-milestone\`
- Fixture commit: PR head terakhir
- Database: SQLite temporer, termasuk reopen dari file database
- External calls: 0; runner, dispatcher, notifier, SCM, publisher, dan artifact
  backend seluruhnya fake/local
- Credential: tidak ada credential nyata; payload redaction tetap diuji

## Hasil matrix

| Boundary | Bukti test | Hasil |
| --- | --- | --- |
| Empty DB sampai fake publish | \`tests/test_qa1_milestone.py::test_qa1_empty_database_to_fake_publish_and_restart\` | Passed |
| Sebelum dispatch call | \`tests/test_scheduler_recovery.py::test_crash_before_provider_call_returns_to_pending_for_safe_retry\` | Passed |
| Setelah dispatch diterima tetapi handle belum durable | \`tests/test_scheduler_recovery.py::test_ambiguous_launch_reconciles_without_duplicate_launch\` | Passed |
| Callback duplikat dan out-of-order | \`tests/test_scheduler_recovery.py::test_duplicate_and_out_of_order_callbacks\` | Passed |
| Payload/idempotency drift | \`tests/test_sqlite_store.py::test_idempotency_replays_result_and_rejects_payload_drift\` | Passed |
| Lease takeover dan stale fencing writer | \`tests/test_sqlite_store.py::test_lease_takeover_increments_fencing_and_rejects_stale_writer\` dan \`tests/test_scheduler_recovery.py::test_recovery_marks_dispatch_without_handle_unknown_and_stale_fence_is_rejected\` | Passed |
| Artifact digest, immutable write, missing/corrupt content | \`tests/test_phase1_adapters.py::test_artifact_store_hash_immutability_and_missing_content\` dan \`tests/test_qa1_milestone.py::test_qa1_corrupt_or_missing_artifact_fails_closed\` | Passed |
| Publish tanpa approval dan target drift | \`tests/test_phase1_adapters.py::test_publish_requires_human_approval_and_rejects_target_drift\` dan E2E approval denial | Passed |
| Outbox failure, retry, dead-letter, duplicate notification | \`tests/test_phase1_adapters.py::test_notification_failure_does_not_rollback_domain_mutation\`, \`test_repeated_consumer_failure_is_dead_lettered\`, dan E2E duplicate delivery | Passed |
| Restart persistence | E2E test reopen database dan verifikasi task/attempt/gate/publish/outbox/artifact | Passed |
| Cross-project/core import boundary | \`tests/test_qa1_milestone.py::test_qa1_scheduler_rejects_cross_project_dispatch_and_preserves_audit\` dan \`tests/test_qa1_guards.py\` | Passed |
| CI/lint | \`pytest\` dan \`ruff check .\` pada workflow CI | Passed |

## Evidence minimum

- deterministic IDs dan idempotency key: \`qa1:attempt:1\`, \`publish-event-1\`;
- audit IDs: scheduler audit dan \`publish-audit-1\`;
- outbox ID: \`publish-event-1\`, delivery unik per consumer;
- artifact digest: dicatat pada tabel artifact dan payload publish;
- fake provider call count: dispatch ambiguity diverifikasi tidak meluncurkan ulang;
- restart: SQLite file ditutup lalu dibuka kembali;
- redaction: event/audit/artifact payload tetap tidak membawa secret mentah.

## Residual gaps yang disengaja

- Provider HTTP, GitHub App, callback signature, transport/API, UI, object
  storage, backup/restore, dan deployment production belum dijalankan. Itu tetap
  ditutup oleh gate dan issue fase berikutnya.
- Publish restart dengan side effect provider nyata belum dapat dibuktikan tanpa
  provider sandbox. Fake publisher hanya membuktikan human gate, reviewed-head,
  dan target-drift secara lokal.
- Observability lanjutan, SLO, retention, serta incident drill berada di #8/#9/#12.

QA-1 tidak boleh dianggap production-ready hanya dari bukti ini. Transport dan
provider nyata tetap tertutup sampai seluruh residual gap memiliki issue dan
security/reliability gate yang lulus.
