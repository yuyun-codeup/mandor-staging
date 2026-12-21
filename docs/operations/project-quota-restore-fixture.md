# Rehearsal restore satu proyek dengan kuota lokal

[Issue #130](https://github.com/yuyun-codeup/mandor-staging/issues/130) melanjutkan [restore graf #100](project-restore-fixture.md) dan [kuota durable #120](../qa/durable-project-quota.md). Ini fixture SQLite disposable, **bukan** restore produksi, format backup umum, rollout multi-project, atau bukti staging.

```sh
python -m pip install -e '.[dev]'
python -m mandor_lab.storage.project_quota_restore
pytest tests/test_project_quota_restore.py tests/test_project_restore.py tests/test_durable_project_quota.py
```

CLI tidak menerima argumen, path database, proyek riil, atau input backup. Entry point membuat graf dan reservasi sintetis di sumber in-memory, membuat backup SQLite di direktori sementara yang dimilikinya, membuka backup read-only, dan memakai preflight #100 pada salinan in-memory. Backup fisik fixture memuat dua proyek untuk menguji isolasi; query ekspor dan impor hanya memakai scope target. Proyek tetangga di tujuan adalah fixture berbeda yang sudah ada sebelum restore dan tidak ditimpa. Uji internal membandingkan tetangga sebelum/sesudah serta membuktikan query quota lintas proyek ditolak.

## Manifest internal dan transaksi

- Envelope `mandor.fixture-project-accounting` versi 1 berisi graf task/run/step terikat proyek, satu kebijakan kuota berisi empat limit, penggunaan per jenis, dan receipt berisi fingerprint key/request serta keputusan tersimpan. Maksimum 1.000 row per daftar; fingerprint harus hex lowercase 64 karakter. Penggunaan harus bilangan bulat nonnegatif dan tidak boleh melampaui kebijakan. Scope salah, row asing, receipt duplikat, atau bentuk cacat ditolak.
- Snapshot dinormalisasi dan dibandingkan dengan checksum dari snapshot sumber yang dipercaya dan dipegang terpisah sebelum restore. Checksum ini mendeteksi perubahan data fixture, termasuk penggantian fingerprint receipt yang masih berbentuk hex. Ini bukan tanda tangan, tidak mengautentikasi backup dari luar, dan tidak merekonstruksi raw key, actor atau request. CLI tidak menerima checksum atau paket dari luar.
- Insert target, graf, kebijakan, usage, receipt dan catatan provenance baru ada dalam satu transaksi; konflik dan kegagalan audit membatalkan semua insert. Catatan `fixture.project_restore` menandai asal synthetic backup, checksum dan jumlah receipt. Audit historis, actor, role assignment, secret, attempt, job, artifact, outbox, dan status publish tidak dipulihkan. Skema standar tidak berubah.
- Setelah database tujuan dibuka ulang, fixture memeriksa graf, saldo, receipt dan provenance. Percobaan replay memakai jalur kuota yang sama, actor/role dummy yang dipasang oleh harness (bukan otoritas yang dipulihkan), dan tidak menambah usage. Identitas yang berbeda tidak dapat memakai receipt yang sama.

## Hasil yang diharapkan

Laporan agregat `synthetic-only`: task/run/step masing-masing 1, dua receipt, sisa concurrency 3, replay tanpa pemakaian baru, dan satu provenance event; source dan tetangga tetap utuh. Angka ini tidak berisi ID atau data proyek tetangga, fingerprint, raw request, actor, atau path. Workflow **Project quota restore fixture** menjalankan CLI yang sama dan mengunggah laporan agregat. Exit 0 berarti fixture lulus; exit 1 berarti invariant fixture gagal, bukan diagnosis staging; exit 2 berarti argumen tidak diterima.

Jangan gunakan laporan untuk menggantikan bukti #12/#53. Proyek riil, rotasi key, restore in-place, dan produksi tetap di luar cakupan.
