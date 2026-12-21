# Rehearsal batch migrasi dan pemulihan artefak

Jalankan dari checkout bersih dengan dependensi dev terpasang:

```sh
python -m pip install -e '.[dev]'
python -m mandor_lab.artifacts.batch_rehearsal
pytest tests/test_artifact_batch_rehearsal.py tests/test_artifact_restore_rehearsal.py
```

Demo hanya membuat dua artefak sintetis di direktori yang dimilikinya, menyalin ke **FakeObjectStorage** di memori, mengulang migrasi, lalu memulihkannya ke penyimpanan temporer baru dengan verifikasi. Direktori sementara dibersihkan, tidak ada argumen jalur/akun, dan tidak ada operasi ke penyimpanan nyata. Workflow **Artifact batch fixture** menjalankan entry point yang sama dan menyimpan satu laporan agregat `artifact-batch.json`; workflow CI juga menjalankan pengujian unit dan CLI. Tidak ada bukti staging atau otorisasi guna rollout #32/#12.

## Kontrak manifest v1

API rehearsal menerima bytes JSON untuk `migrate_batch(project, source, target, manifest)` dan `restore_batch(project, source, manifest)`. `project` berasal dari pemanggil sebagai scope independen, bukan diturunkan dari digest atau deklarasi manifest. Pemanggil wajib memasok satu LocalArtifactStore disposable yang telah dipasangkan ke proyek tersebut; store lokal sendiri belum menyimpan project ID pada blob. Target dan sumber object store adalah fake/injectable yang tidak mempunyai kredensial atau jaringan.

Envelope hanya berisi `schema: "mandor.fixture-artifact-batch"`, `schema_version: 1`, `project_id: "fixture-…"` dan `items`. Tiap item hanya berisi:

| Field | Nilai |
| --- | --- |
| `digest` | SHA-256 hex huruf kecil, 64 karakter, tidak boleh duplikat |
| `size_bytes` | Bilangan bulat 0 sampai 262.144; diverifikasi untuk mode content |
| `media_type` | Jenis MIME sederhana tanpa parameter, misalnya `text/plain` |
| `classification` | `fixture`, `internal`, `public`, atau `restricted` |
| `producer_attempt_id` | ID sintetis dengan awalan `fixture-attempt-`, atau `null` |
| `mode` | `content` atau `metadata-only` |

Manifest maksimal 16 KiB, 32 entri, dan total ukuran content yang dideklarasikan maksimal 2 MiB. Empty batch valid (status `empty`, tidak ada mutasi). Skema salah, scope tidak cocok, field asing, item duplikat, atau melampaui batas menolak seluruh manifest sebelum I/O. Digest dan ukuran hanya membuktikan integritas data fixture, bukan identitas pembuatnya. CLI tidak menerima referensi pengguna, data asli, atau input path.

## Semantik batch dan hasil

- **Content:** verifikasi metadata/digest sumber sebelum upload. Hanya upload yang berhasil difinalisasi dianggap tersedia. Verifikasi ulang metadata dan byte dari target; retry terhadap objek yang sudah cocok melaporkan `reused` tanpa upload ulang. Restore membaca hanya objek finalized di proyek yang sama, memverifikasi hash dan referensi, dan memvalidasi salinan di store temporer yang baru.
- **Metadata-only:** migrasi hanya memeriksa sidecar lokal tanpa mengunggah apa pun. Restore hanya memeriksa metadata objek yang sudah finalized, tanpa mengambil atau memverifikasi byte. `metadata_only` tidak dihitung sebagai `copied`, `reused`, atau `restored`. Pending/tombstone tidak dianggap referensi yang bisa digunakan.
- **Hold dan kegagalan:** proses batch tidak menghapus sumber, melepas hold, mengubah retention, atau membuat ulang tombstone. Lanjutkan item lain setelah kegagalan. `partial` berarti ada item berhasil dan ada yang gagal, `failed` berarti semuanya gagal. Tidak ada rollback/commit lintas objek. Kegagalan sesudah finalize dapat meninggalkan objek valid atau objek yang belum terverifikasi di adapter; retry memverifikasi hasilnya lagi, bukan mengklaim bahwa write sama sekali tidak terjadi.
- **Laporan aman:** jumlah per status, urutan item (1-based), kode alasan dan label `synthetic-only`. Tidak memuat digest, ID proyek/attempt, bytes, path atau error mentah. Kode per item: `source_unavailable`, `object_unavailable` (juga mencakup pending/tombstone pada pembacaan), `object_state_conflict`, `integrity_mismatch`, `storage_unavailable`.

Keluaran demo yang sukses memiliki `migration.counts.copied: 2`, `retry.counts.reused: 2`, `restore.counts.restored: 2`, dan `cross_object_atomic: false` di setiap tahap. Pengujian mencakup scope, storage rusak/hilang, partial upload dan retry idempotent, hold/tombstone, serta jalur metadata-only. Untuk migrasi nyata, jangan memakai laporan fixture sebagai data operasional atau persetujuan.
