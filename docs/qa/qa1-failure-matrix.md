# QA-1: test plan dan failure-injection matrix

Status: persiapan QA-1, bukan bukti kelulusan milestone. Dokumen ini menjadi rencana uji yang dapat dieksekusi setelah issue #5 (scheduler/recovery) dan #6 (fake adapters/artifacts/outbox) tersedia.

## Tujuan dan batasan

QA-1 membuktikan bahwa vertical slice lokal tetap aman saat proses berhenti, pesan terduplikasi, callback terlambat, lease berpindah, atau target berubah. Pengujian harus berjalan dengan database kosong, fake runner/publisher, dan artifact store lokal. Tidak ada akun provider, GitHub API, publish nyata, jaringan keluar, atau credential produksi.

Setiap skenario mencatat:

- state sebelum fault dan state durable sesudah fault;
- error/kode audit yang terlihat;
- tindakan recovery dan apakah retry aman;
- bukti idempotency (hasil identik, tidak ada side effect duplikat);
- audit/outbox evidence, termasuk event yang tersimpan dan status delivery.

## Skenario E2E minimum dari empty database

1. Buat satu project dan task dari database kosong.
2. Buat run dan step; claim lease dengan worker identity dan fencing token.
3. Dispatch ke fake runner, terima report, simpan artifact content-addressed.
4. Jalankan review gate; tanpa approval manusia, publish harus tetap tertahan.
5. Beri approval yang sesuai, lakukan fake/local publish, dan tulis audit event.
6. Flush outbox secara idempotent; restart process pada setiap boundary yang diuji.
7. Verifikasi state akhir, artifact digest, audit trail, dan tidak ada duplicate side effect.

Fixture harus memakai satu project default, clock yang dapat dikontrol, deterministic IDs/payloads, dan fake adapters yang dapat diinjeksi fault-nya.

## Failure-injection matrix

| Boundary / fault | Injeksi | State/error yang diharapkan | Recovery dan bukti |
| --- | --- | --- | --- |
| Sebelum dispatch call | Worker berhenti setelah lease/attempt durable, sebelum fake runner dipanggil | Attempt tetap queued/running sesuai transition; tidak ada klaim ganda | Recovery scan boleh retry dengan idempotency key yang sama; audit menunjukkan satu command |
| Sesudah provider menerima dispatch, sebelum handle tersimpan | Fake runner mengembalikan timeout/connection loss | Attempt menjadi UNKNOWN (bukan failed otomatis) | Reconciliation memakai idempotency key/provider query; dilarang blind retry; audit mencatat alasan |
| Report diterima dua kali | Kirim payload report identik dua kali | Satu transition dan satu artifact reference; second call replay | Response/result identik, unique scope key tetap satu, outbox tidak menggandakan event |
| Report payload drift | Kirim key sama dengan payload berbeda | Conflict/idempotency error; state tidak berubah | Audit menyimpan conflict, operator dapat melihat hash lama dan baru |
| Callback out-of-order | Kirim terminal callback setelah cancel/final state | Callback diabaikan atau ditolak sesuai transition table | Tidak ada downgrade state; rejection/audit evidence tersedia |
| Callback hilang | Fake runner tidak pernah mengirim callback | running/UNKNOWN terlihat durable dan timeout terukur | Poll/reconcile menghasilkan bounded retry atau terminal recovery; tidak ada silent success |
| Lease/fencing stale writer | Worker A menulis setelah lease diambil worker B | lease_lost/fencing error; tidak ada mutation oleh A | Worker B tetap authoritative; audit menyimpan token/owner yang ditolak |
| Worker restart saat report | Kill lalu start ulang setelah receive/before commit | Recovery membaca durable command/attempt | Report diproses sekali; duplicate callback aman |
| Artifact hilang/korup | Hapus blob atau ubah digest sebelum gate | artifact_missing/artifact_invalid; gate gagal tertutup | Publish blocked, audit menyimpan expected digest, retry tidak membuat artifact palsu |
| Outbox commit/delivery | Commit domain sukses lalu delivery gagal; restart dispatcher | Domain state tetap committed, outbox pending/retryable | Retry dengan event ID yang sama, backoff/dead-letter terukur, no duplicate notification |
| Publish tanpa approval | Panggil publisher sebelum approval atau dengan approval kadaluarsa | approval_required/policy error; publish tidak dipanggil | Audit menunjukkan denial dan actor; credential tidak pernah masuk worker |
| Publish head drift | Ubah target head setelah review/approval, sebelum publish | target_drift; publish dibatalkan | Memerlukan re-review/approval baru; old approval tidak dipakai ulang |
| Publish restart | Kill setelah request publish dikirim, sebelum result tersimpan | Publish attempt UNKNOWN/reconciling | Reconcile memakai idempotency key/provider state; tidak blind duplicate publish |
| Database restart/lock | Tutup koneksi atau inject transient lock saat transition/outbox | Transaction rollback atomik; tidak ada half-state | Retry bounded; invariant dan audit tetap konsisten setelah reopen |

Kode state/error pada tabel harus dipetakan ke contract enum yang dibekukan oleh issue #5/#6. Jangan menambah string ad-hoc di test.

## Acceptance gates

- pytest menjalankan E2E happy path dan seluruh skenario matrix dengan database temporer.
- ruff check . (atau lint command resmi repository) bersih.
- Import boundary: domain/contracts tidak mengimpor adapter, transport, atau provider SDK.
- Test core tidak melakukan network access. CI menolak socket/network yang tidak diizinkan.
- Tidak ada secret literal; fixture menggunakan fake credentials dan redaction assertion.
- Restart/retry test membuktikan deterministic idempotency key, payload hash conflict, dan satu audit/outbox record per logical command.
- Fencing test membuktikan stale writer tidak dapat mengubah state, artifact, approval, atau publish.
- Artifact test memverifikasi digest sebelum gate/publish dan tidak menerima path traversal.
- Head-drift test membuktikan approval terikat pada target snapshot dan invalid setelah drift.
- Failure test menyimpan bukti minimum: input ID, injected fault, before/after state, error code, retry count, audit IDs, outbox IDs, artifact digest, dan provider-call count (fake only).

## Format bukti per skenario

    scenario:
    fault:
    fixture_commit:
    before_state:
    after_state:
    error_code:
    recovery_action:
    idempotency_key:
    payload_hash:
    audit_event_ids:
    outbox_event_ids:
    artifact_digests:
    fake_provider_call_count:
    network_calls: 0
    secret_scan: passed
    result: passed|failed

QA-1 dinyatakan siap ditutup hanya jika semua gate lulus pada clean checkout, fault injection dapat diulang, dan tidak ada unresolved UNKNOWN, stale-fencing write, duplicate side effect, atau approval bypass. Jika fault belum dapat direconcile dengan aman, tandai sebagai blocker untuk issue #7, bukan sebagai pass.

## Urutan eksekusi

1. Bekukan transition/error enum dan idempotency contract dari #5/#6.
2. Implementasikan fixture dan fake fault hooks tanpa provider nyata.
3. Jalankan happy path lalu matrix berdasarkan boundary (dispatch, report, artifact, outbox, publish, restart).
4. Simpan ringkasan hasil pada issue #7; buka issue follow-up untuk setiap blocker.
5. Hanya setelah QA-1 lulus, lanjutkan transport/observability (#8) dan security/reliability (#9).
