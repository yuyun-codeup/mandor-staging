# QA-2: regression dan staging rehearsal evidence

Status: **protocol dan local/fake evidence**. Dokumen ini bukan bukti staging
atau production readiness. Issue #12 tetap terbuka sampai rehearsal staging
yang berwenang memiliki evidence terlampir, restore/key-rotation drill selesai,
owner sign-off diterima, dan go/no-go diputuskan.

Jalankan [dry-run kesiapan operator](../operations/operator-fixture-dry-run.md) untuk manifest publik fixture. Hasilnya tetap HOLD dan bukan bagian dari sign-off staging.

## Tujuan dan batas aman

QA-2 menjaga satu matriks untuk regresi lokal/fake, failure injection, dan
rehearsal staging. Regression lokal tidak boleh membuka network, provider account,
credential, deployment, merge, publish, atau side effect eksternal. Rehearsal
staging hanya boleh dijalankan operator pada environment yang dipilih secara
eksplisit, dengan destination terisolasi dan policy gate tetap aktif.

Status evidence harus salah satu dari:

- **automated-local**: test fixture/fake yang sudah ada dan dijalankan oleh CI;
- **protocol-only**: langkah aman sudah didokumentasikan, tetapi belum ada test
  atau run evidence yang dapat diklaim;
- **staging-pending**: membutuhkan run staging terotorisasi dan tidak boleh
  dianggap pass sampai evidence record lengkap.

## Regression gate saat ini

Workflow [CI](../../.github/workflows/ci.yml) adalah sumber perintah saat ini.
Gunakan `uv` versi yang dipin pada [pyproject.toml](../../pyproject.toml)
(0.13.15 pada revisi ini), dari clean checkout dengan Python 3.11:

~~~bash
uv sync --locked --python 3.11
uv run --locked python -m pytest
uv run --locked ruff check .
~~~

Extra `pip install -e ".[dev]"` tetap tersedia untuk kompatibilitas, tetapi
bukan recipe CI terkunci. Penyiapan dependency dapat memerlukan jaringan package
registry sesuai kebijakan; test lokal/fake setelah sync tidak menghubungi provider.

Baseline historis (104 tes, sebelum migrasi uv):

- commit [38da376e98af07518efb8025e51a805369a7a4b4](https://github.com/yuyun-codeup/mandor-staging/commit/38da376e98af07518efb8025e51a805369a7a4b4);
- post-merge push [run #238](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50641920679) berstatus **success** (104 tests + Ruff);
- [PR #65](https://github.com/yuyun-codeup/mandor-staging/pull/65) menambahkan
  preflight liveness/readiness matrix dan CI pull request juga berstatus
  **success** (104 tests + Ruff);
- run tersebut hanya membuktikan local/fake regression, bukan staging atau
  production.

Bukti harus dicatat pada commit yang diuji. Jangan menyalin hasil run lama untuk
commit baru. Jika dependency install, test, atau lint gagal, readiness tetap
false dan buka defect/maintenance issue.

## Failure-injection dan E2E matrix

| Skenario | Precondition/fault injection | Expected safe outcome dan recovery | Evidence sekarang | Resume/stop |
| --- | --- | --- | --- | --- |
| Empty DB sampai fake/local publish | DB temporer, project/task/run/attempt, review, approval manusia | State, artifact digest, audit, dan outbox konsisten; publish tanpa approval ditolak | automated-local: QA-1 #7, tests/test_qa1_milestone.py | Resume hanya bila semua invariant lulus; stop bila duplicate side effect |
| Ambiguous launch / process crash | Runner menerima dispatch lalu proses berhenti sebelum handle tersimpan | Attempt menjadi UNKNOWN; lookup/reconcile, bukan blind retry | automated-local: test_ambiguous_launch_becomes_unknown_and_requires_recovery | Stop jika retry dapat meluncurkan dua kali |
| Heartbeat stale / deadline | Lewati heartbeat atau majukan clock melewati deadline | Stale menjadi UNKNOWN, deadline menjadi TIMED_OUT; audit reason terlihat | automated-local: test_heartbeat_timeout_and_process_timeout_are_distinct | Operator memilih reconcile/cancel; jangan auto-resume tanpa bukti |
| Callback replay / out-of-order | Kirim delivery ID dua kali atau callback terminal lalu state lama | Replay menjadi no-op/tercatat; state monotonic dan scope terikat | automated-local: runner callback tests dan test_callback_replay_guard_has_bounded_window | Stop bila callback dapat downgrade state |
| Stale lease/fencing | Worker lama menulis setelah lease berpindah atau expiry | lease_lost/fencing error; tidak ada mutation oleh stale writer | automated-local: QA-1 #7/#41 evidence | Stop bila stale writer mengubah state/artifact/publish |
| Outbox failure/dead-letter | Commit domain sukses, delivery gagal, consumer restart/poison event | Domain tetap committed; retry bounded, event ID sama, poison masuk dead-letter | automated-local: transport/observability tests dan #33 evidence | Stop hot-loop; replay hanya setelah root cause dan idempotency check |
| Artifact missing/corrupt | Hapus/ubah blob sebelum review/publish gate | artifact_missing/invalid; publish blocked dan recovery/audit terlihat | automated-local: QA-1 #7/#41 evidence | Stop bila gate menerima digest yang tidak cocok |
| Reviewed/target head drift | Ubah target setelah review/approval sebelum publish | target_drift; approval lama tidak dipakai; perlu re-review | automated-local: QA-1 #7/#41 evidence | Stop publish; human approval baru wajib |
| Secret/redaction/path boundary | Masukkan token-like text, private key, traversal/symlink fixture | Request ditolak atau diagnostic ter-redact; tidak ada secret durable | automated-local: tests/test_security_reliability.py | Stop route bila raw value masuk event/log/audit/artifact |
| Liveness/readiness query preflight | Kirim readiness tanpa, kosong, whitespace, atau non-string project_id dengan evidence source fake yang merekam panggilan | invalid_request, correlation dipertahankan, evidence call count 0 untuk scope invalid; valid control call count 1; tidak ada mutation atau publish authorization | automated-local: tests/test_readiness_boundary.py, docs/readiness-query-contract.md, PR #65 | Stop bila malformed scope memanggil evidence/provider route atau menghasilkan publish_authorized |
| Backup/restore isolated | Backup DB ke destination baru; restore ke copy terisolasi | Integrity/SHA/schema/counts diverifikasi; outbox/audit diperiksa sebelum keputusan | automated-local: test_backup_restore_and_integrity_evidence; staging drill pending | Jangan replace DB live otomatis; stop bila integrity mismatch |
| Switch/rollback referensi dummy | Pindah ke reference/revision dummy yang baru, lalu kembali ke dummy semula | Cek referensi individual berpindah sehat → unavailable → sehat setelah reopen; tepat satu rollback tercatat tanpa nilai key | automated-local: [#151](../operations/durable-project-config.md#switch-dan-rollback-referensi-dummy); staging drill pending | Stop bila resolver, secret manager, atau credential nyata diperlukan |
| SQLite contention/recovery | N=1,2,4,8,16 writer pada DB disposable; restart worker dan expire lease | Aggregate latency/lock/retry/recovery dicatat; tidak ada duplicate mutation | protocol-only; hasil staging pending di #12/#34 | Stop/ADR bila threshold provisional terlampaui atau UNKNOWN unresolved |
| Emergency publish brake | Aktifkan brake sebelum publish claim | Claim baru tertahan, evidence tetap queryable, audit merekam actor/reason | protocol-only; staging drill pending | Resume hanya dengan reviewed head, target head, policy revision, dan approval |

Status automated-local di atas merujuk pada fixture/test atau evidence QA yang
sudah ada; status itu tidak mengubah tiga blocker staging pada issue #12:
contention measurement, isolated restore/key-rotation rehearsal, dan owner
go/no-go sign-off.

## Runbook rehearsal staging yang aman

Sebelum memilih target dan jendela, lihat [kartu keputusan operator](../operations/operator-rehearsal-decision-card.md) untuk membedakan rehearsal, izin sandbox, dan keputusan rilis. Kartu tidak memberi izin menjalankan salah satunya.

1. **Freeze dan identifikasi.** Catat commit SHA, config revision, schema
   version, operator, environment identifier, dan alasan rehearsal. Pastikan
   provider nyata, public publish, autonomous merge, dan live credential route
   masih disabled.
2. **Preflight.** Jalankan recipe regression uv terkunci di atas pada clean checkout.
   Periksa readiness, migration version, backup window, emergency brake, serta
   repository/capability allowlist. Jika salah satu tidak sehat, jangan lanjut.
3. **Crash/UNKNOWN.** Gunakan fake/local runner atau staging sandbox yang
   disetujui untuk menghentikan proses setelah acceptance boundary. Reconcile
   berdasarkan idempotency key. Jangan blind retry atau memanggil publish.
4. **Lease/callback/outbox.** Expire lease, replay delivery, kirim callback
   out-of-order, dan matikan consumer pada destination disposable. Verifikasi
   fencing, dedupe, bounded retry, dan dead-letter.
5. **Artifact/head gate.** Uji missing/corrupt digest dan target-head drift pada
   copy disposable. Pastikan publish brake menolak mutation dan audit aman.
6. **Backup/restore.** Tulis backup ke lokasi baru; verifikasi integrity check,
   SHA-256, schema, row counts, audit continuity, dan outbox replay pada copy
   terisolasi. Tidak ada replace database live.
7. **Switch dan rollback referensi dummy.** Di target rehearsal yang disetujui,
   pindahkan pointer antar revisi dummy dan kembalikan ke versi semula. Uji
   referensi dummy yang hilang dan route fail-closed. Jangan menghubungi secret
   manager, membaca nilai key, merevoke, atau merotasi credential nyata.
   Aksi credential nyata memerlukan izin dan prosedur terpisah.
8. **Contention.** Sebelum workload, verifikasi provenance build SQLite sesuai
   #53 dan kondisi database filesystem, host akses, serta pengaturan efektif
   pada koneksi aplikasi sesuai [protokol contention](../operations/sqlite-contention-evidence.md#reproducible-rehearsal).
   Jika belum terverifikasi, tahan matrix. Jalankan matrix worker count dan
   command mix yang sudah disetujui. Simpan hanya aggregate
   counts/latency/error/recovery, bukan payload, prompt, atau secret.
9. **Closeout.** Hentikan semua claim/publish yang masih ambigu, isi evidence
   record, minta reviewer menilai stop conditions, dan tautkan hasil ke #12.
   Tanpa evidence lengkap, readiness tetap false.

Runbook ini tidak memberi izin untuk menghubungi provider atau menjalankan
production side effect. Bila rehearsal memerlukan izin, environment, atau
credential yang belum tersedia, tandai **blocked** dan jangan mengganti dengan
data contoh.

## Evidence record (satu per skenario)

~~~text
scenario:
status: automated-local | protocol-only | staging-pending | blocked
fixture_or_environment:
commit_sha:
run_id:
date_window_utc:
operator:
reviewer:
commands:
fault_injection:
before_state:
after_state:
expected_safe_outcome:
error_code_and_audit_ids:
recovery_action:
idempotency_key_or_external_event_id:
artifact_digests_or_aggregate_metrics:
fake_provider_call_count:
network_calls: 0 | explicitly-authorized-staging-only
secret_scan: passed | failed | not-run
rollback_or_brake_result:
blockers:
result: passed | failed | not-claimed
~~~

result: passed tidak sah bila run_id, commit_sha, operator, reviewer,
bukti aggregate/artifact, atau stop-condition review kosong. not-claimed adalah
nilai yang benar untuk protocol-only dan staging-pending.

## Security/reliability mapping

- SR-001--SR-003: secret-reference-only, redaction, untrusted input;
- SR-004--SR-005: replay/dedupe dan path/workspace containment;
- SR-006--SR-010: project isolation, capability, UNKNOWN/reconciliation,
  transactional outbox/dead-letter;
- SR-011--SR-013: backup/restore, migration boundary, key rotation;
- SR-014--SR-016: emergency brake, audit integrity, readiness/test isolation/preflight evidence lookup.

Checklist lengkap ada di docs/security-readiness-checklist.md; runbook dasar
ada di docs/security-reliability-evidence.md dan docs/production-readiness.md.
Dokumen ini hanya mengonsolidasikan status QA dan tidak menggantikan test,
audit record, atau owner approval.

## Open gaps

- Staging contention, restore, dan key-rotation run evidence belum tersedia.
- Replay dedupe lintas proses dan artifact object-storage belum menjadi bukti
  durable foundation.
- Tidak ada staging/provider/production evidence yang boleh diisi oleh worker
  ini. Gap di atas tetap blocker #12 dan harus ditutup operator yang berwenang.
