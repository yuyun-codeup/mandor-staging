# Rehearsal kebijakan dan reservasi kuota proyek

Setelah memasang checkout Mandor (`python -m pip install -e .`), jalankan:

```sh
python -m mandor_lab.quota_rehearsal
```

Perintah ini tidak menerima argumen atau path eksternal. Ia membuat SQLite temp baru, memakai dua proyek dan principal sintetis, menutup/membuka database, lalu menghapus fixture. Bukti JSON berlabel `synthetic-only`: policy dan penggunaan bertahan, retry tidak menambah pemakaian, batas dan akses antarproyek ditolak, serta sisa concurrency A/B masing-masing 0/5. Kegagalan mengembalikan exit 1 dengan kode tetap tanpa isi exception.

## Boundary dan kebijakan

- Jalur ini **opt-in**: `ApplicationBoundary(..., project_quota_view=DurableProjectQuota(...))` memakai SQLite store yang sama. Tanpa binding durable, kedua command ditolak. Implementasi view in-memory untuk query lama tetap tersedia. Fixture ini bukan hook enforcement scheduler atau jalur publish/deploy.
- Principal terdiri dari proyek, aktor opaque, dan role yang diikat oleh pemanggil tepercaya, bukan dari payload. Command menolak field tambahan. Project admin saja boleh `configure_project_quota`; role yang punya `run` bisa reserve concurrency/artifact/retention, role yang punya `enqueue` bisa reserve queue. Query `project_quota_audit` tetap untuk role yang punya `audit`. Proyek lain tidak dibaca/dimutasi meski ID-nya valid.
- Command konfigurasi menerima `project_id`, `idempotency_key`, dan `policy` dengan tepat empat batas: `max_concurrency`, `max_artifact_bytes`, `max_retention_seconds`, `max_queue_depth`. Project harus sudah ada. Policy awal eksplisit; tanpa policy, reservasi ditolak. Penurunan batas di bawah nilai terpakai juga ditolak.
- Command reservasi menerima `project_id`, `idempotency_key`, `quota`, dan `amount` bilangan bulat positif. Nilai wajib muat signed integer SQLite. Sisa anggaran hanya ditampilkan oleh query terotorisasi. Keempat dimensi memakai penghitung agregat sesuai policy; fixture ini tidak menjadwalkan expiry, release, atau retensi produksi.
- Key idempotency berlaku per proyek untuk **kedua command**. Request valid yang sama dari principal yang sama mengulang keputusan awal, termasuk denial kuota, meski policy kemudian berubah. Key yang sama dengan isi, command, atau principal berbeda menghasilkan `idempotency_conflict` tanpa perubahan pemakaian. Untuk percobaan baru setelah denial, gunakan key baru.
- Satu transaksi `BEGIN IMMEDIATE` menyimpan perubahan policy/pemakaian (jika berhasil), receipt, dan audit sebelum mengembalikan hasil. Penolakan role/scope untuk principal proyek yang ada dicatat tanpa mengklaim key. Audit berisi kode keputusan dan pseudonim aktor fixture; target proyek yang ditolak, nilai kuota, request body, serta key asli tidak disalin ke audit. Tidak ada site, provider, network, credential, staging, atau bukti #12. #28 tetap terpisah.

Workflow **Durable project quota fixture** menjalankan perintah pemilik. **CI** menguji migrasi schema versi 2 → 3, rollback saat audit gagal, reopen, big integers, peran/scope, key drift, dan dua koneksi SQLite bersamaan.
