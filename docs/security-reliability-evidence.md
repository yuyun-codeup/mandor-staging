# Security dan reliability evidence (QA-2 foundation)

Dokumen ini mencatat bukti executable yang masuk pada PR ini. Ia berlaku untuk
SQLite dan fake/local boundary saja, bukan bukti bahwa provider nyata atau
production deployment siap.

## Kontrol yang dapat diulang

| Kontrol | Bukti |
| --- | --- |
| Secret-reference-only dan redaction | `tests/test_security_reliability.py::test_secret_boundary_allows_references_but_rejects_raw_material` dan `test_redaction_covers_keys_and_credential_shaped_text` |
| Path containment | `test_workspace_path_containment_rejects_traversal_and_symlink_escape` |
| Callback replay | `test_callback_replay_guard_has_bounded_window` |
| Backup/restore dan integrity | `test_backup_restore_and_integrity_evidence` |
| Audit integrity | `test_audit_fingerprint_detects_tampering` |

CI harus menjalankan `pytest` dan `ruff check .`. Bukti tidak boleh menyimpan
secret value, raw provider payload, atau full prompt.

## Runbook failure drills

1. **Secret muncul pada payload atau diagnostic.** Hentikan route terkait,
   simpan hanya evidence yang sudah di-redact, dan tandai readiness gagal.
   Jangan kirim ulang payload. Rotasi/revoke secret dilakukan oleh operator
   secret manager, di luar foundation ini.
2. **Callback duplicate/replay.** Kembalikan `conflict` dan jangan dispatch
   atau publish ulang. Periksa deduplikasi durable di transport/store sebelum
   membuka kembali route. `ReplayGuard` hanya first check in-memory.
3. **Backup/restore.** Buat backup baru ke path yang belum ada dengan
   `backup_database`, periksa `integrity_check`, SHA-256, schema version, dan
   table counts. Gunakan `restore_database` ke direktori terisolasi; inspeksi
   data dan outbox sebelum memilih penggantian database live.
4. **Dead-letter, provider unavailable, atau rate limit.** Jangan retry hot-loop.
   Pertahankan event ID, consumer ID, attempts, dan safe reason. Perbaiki
   dependency/policy lalu replay terkontrol dengan idempotency key yang sama.
5. **UNKNOWN atau target drift.** Jangan meluncurkan atau publish ulang secara
   buta. Tandai `UNKNOWN`/`RECONCILING`, lakukan lookup provider/SCM,
   rekonsiliasi artifact dan target head, lalu minta keputusan operator.
6. **Migration gagal atau rollback diminta.** Hentikan claims, ambil backup,
   lakukan migrasi pada copy terisolasi, dan jangan downgrade binary ke schema
   yang tidak dapat dibaca. Readiness tetap false sampai rekonsiliasi selesai.
7. **Emergency publish brake.** Hentikan claims publish baru, pertahankan
   review/audit evidence, cek reviewed head, target head, policy revision, dan
   reviewer identity. Resume hanya setelah gate manusia dipenuhi.

## Batas yang masih terbuka

- ReplayGuard belum durable lintas proses; transport callback harus menambahkan
  signature, expiry, project/attempt binding, dan external-event dedupe.
- Fingerprint audit adalah evidence yang harus disimpan di lokasi operator yang
  terlindungi; durable append-only/WORM storage belum termasuk foundation.
- Backup belum mencakup object-storage artifacts atau provider state. Hal itu
  menjadi gate lanjutan sebelum provider nyata.
- Tidak ada credential resolver, network client, GitHub App, cloud runner, UI,
  atau production side effect pada PR ini.
