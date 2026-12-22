# Revisi konfigurasi proyek yang tahan restart

[Issue #135](https://github.com/yuyun-codeup/mandor-staging/issues/135) melengkapi penyimpanan konfigurasi lokal. Migrasi SQLite v4 menambah `project_config_revisions` dan `project_config_active` tanpa menulis ulang data lama. `ApplicationBoundary` memakai `SQLiteConfigRegistry` secara default jika store adalah SQLite. Pemanggil fixture yang menginjeksi `ConfigRegistry()` tetap memperoleh perilaku in-memory, termasuk jalur pilot yang lama. Tidak ada perubahan workflow registry, policy role, kemampuan publish, provider, atau network.

## Jalankan dari checkout

```sh
python -m pip install -e '.[dev]'
python -m mandor_lab.config_rehearsal
pytest tests/test_config_sqlite.py tests/test_config_topology.py tests/test_phase2_transport.py
```

CLI menggunakan database disposable tanpa argumen dan mengeluarkan jumlah revisi serta status reopen, rollback, retry dan pin run. Tidak menyalin payload atau identity. Workflow CI menjalankan CLI tersebut dan menguji migrasi v3→v4, dua koneksi yang bersaing, scope, kegagalan audit, dan API melalui `LocalTransport`. Ini bukti lokal, bukan sign-off staging.

## Switch dan rollback referensi dummy

Latihan [#151](https://github.com/yuyun-codeup/mandor-staging/issues/151) memakai perintah yang sama dan mengecek sebagian SR-013 dalam fixture. Dua revisi menyimpan **label sintetis**, bukan nilai credential atau locator secret manager. Readiness query membaca revisi yang benar-benar aktif dari SQLite, hanya di proyek yang diikat, lalu memakai peta status tetap di memori. Tidak ada lookup network, env credential, atau resolver secret.

- Awalnya, cek individual referensi lulus dari revisi A.
- Sesudah switch ke B dan database dibuka ulang, cek individual gagal dengan `secret_reference_unavailable` walaupun revisi A masih ada. Label dummy yang tidak dikenal juga tidak tersedia; label hilang atau bentuk yang bukan dummy menghasilkan `missing_secret_reference`. Scope asing tidak dibaca dan evidence tetap unavailable.
- Setelah rollback dan reopen berikutnya, cek individual kembali lulus. Hanya satu catatan audit rollback meski command dipanggil dua kali, dan pin legacy `default` serta pin run lama tidak berubah. Tidak ada enqueue, dispatch, event outbox, atau publish.

Baca `reference_checks` pada output: `initial` lulus, `after_switch_reopen` gagal, dan `after_rollback_reopen` lulus. Laporan hanya berisi status, kode alasan, dan hitungan; bukan label, payload, atau identitas. `release_decision` tetap `HOLD` dan `publish_authorized` tetap `false`. Cek ini tidak membuat readiness keseluruhan sehat, membuktikan enforcement pada layanan, atau menyatakan rotasi/revoke/staging siap.

## Kontrak operasional lokal

- Buat proyek terlebih dahulu. Command `create_config_revision` menyimpan snapshot satu revisi dengan version integer positif dan payload JSON maksimal 64 KiB. ID revisi dan version masing-masing unik **dalam proyek**, bukan global. Snapshot tidak bisa ditimpa; hasil baca juga tidak memakai alias mutable ke snapshot sumber.
- `activate_config` dan `rollback_config` hanya memindahkan pointer proyek. Generasi pointer menjaga compare-and-set apabila dua koneksi membaca state lama bersamaan, termasuk kasus A→B→A. Retry ke target yang sudah aktif tidak menambah generasi atau audit, sementara write yang sudah stale ke target lain mendapat `config_conflict`. Jika perlu menindaklanjuti konflik, baca ulang kondisi proyek dan putuskan ulang; jangan retry membabi buta. Revisi aktif sebelumnya menjadi retired, tetapi masih bisa diaktifkan lagi.
- Default SQLite memeriksa revisi aktif yang sudah tervalidasi dan mem-pin run baru **di transaksi write yang sama**. Referensi eksplisit yang stale ditolak sebelum insert; proyek tanpa konfigurasi aktif tetap memakai pin legacy `default`. Kata `default` dicadangkan pada registry durable agar pin run lama tidak bisa diberi arti baru. Rollback tidak merevisi pin run lama. Tidak menambahkan foreign key atas pin legacy atau mengubah jalur scheduler/pilot.
- Registry yang dikomposisikan dengan `bound_project_id` menolak permintaan scope lain sebelum baca/tulis. Registry lokal tanpa binding tetap merutekan data melalui project ID dan FK komposit; ini tidak menggantikan authorization caller. Tidak ada grant/role baru.
- Audit berisi jenis tindakan, identitas/versi revisi, dan generasi saja; tidak memuat isi konfigurasi atau secret. Payload yang perlu disunting oleh redaction guard tidak diterima ke SQLite. Guard ini bukan alat deteksi seluruh rahasia; jangan memberi nilai kredensial ke registry. Jika audit gagal, write konfigurasi dan pointer ikut rollback secara atomik.

Tidak melakukan deployment atau rilis. #12 dan #53 tetap membutuhkan bukti staging dan keputusan operator yang berwenang.
