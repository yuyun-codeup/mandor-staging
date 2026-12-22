# Plugin lokal Mandor

Plugin adalah kemampuan adaptor yang **sudah termasuk di wheel yang ditinjau**. Perintah
`install` hanya mendaftarkan konfigurasi pada satu project. Tidak ada unduhan, pemuatan
modul dari paket pihak ketiga, eksekusi shell, atau pencarian otomatis di lingkungan Python.
Tidak diperlukan akun, token, atau koneksi provider.

## Coba dari awal hingga akhir

Dari checkout, jalankan contoh berikut. Ganti `/path/to/private-dir/plugins.db` dengan
path **baru** di direktori lokal milik Anda sendiri (bukan database aplikasi atau production).
Perintah `catalog` dan `describe` tidak membaca atau membuat file. Untuk contoh selesai satu
kali, gunakan ID project dan database yang belum digunakan.

```sh
uv run --locked mandor plugins catalog
uv run --locked mandor plugins describe fake-tracker
DB=/path/to/private-dir/plugins.db
plugins() { uv run --locked mandor plugins --db "$DB" --project demo "$@"; }

plugins install fake-tracker --ref fixture_ref=fixture://tracker/ready
plugins enable fake-tracker --expected 1
plugins list
plugins use fake-tracker query
plugins pin fake-tracker --run sample-run
plugins configure fake-tracker --expected 2 --ref fixture_ref=fixture://tracker/empty
plugins use fake-tracker query
plugins rollback fake-tracker --expected 3 --to 2
plugins disable fake-tracker --expected 4
plugins uninstall fake-tracker --expected 5
plugins snapshot fake-tracker --run sample-run
plugins audit --after 0 --limit 20
```

Query pertama membaca satu task `demo-task` dari `FakeTracker`; query kedua menghasilkan
daftar kosong. Setelah uninstall, `list` kosong, tetapi `snapshot` tetap menampilkan revisi
**2**. Catatan historis bukan izin untuk menjalankan plugin yang dinonaktifkan. Untuk register
ulang gunakan revisi tombstone dari `inspect` (misalnya `install … --expected 6`).
Anda juga dapat memverifikasi JSON manifest secara eksplisit:

```sh
uv run --locked mandor plugins describe fake-tracker | plugins install fake-tracker \
  --expected 6 --manifest-stdin --ref fixture_ref=fixture://tracker/ready
```

Dari luar checkout, pakai wheel yang sudah dibangun: ganti `uv run --locked mandor` dengan
`uvx --offline --from /absolute/path/to/mandor-0.1.0-py3-none-any.whl mandor`.
Perintah itu menginstal **Mandor** dari wheel lokal; tidak menginstal paket plugin eksternal.

## Perilaku dan batas kepercayaan

- Hanya manifest API 1 dari katalog terkompilasi yang diterima. Semua field wajib cocok
  dengan descriptor, termasuk kind, ID, version, capabilities dan required_config. JSON
  dibatasi 4 KiB; key ganda, field otoritas/entrypoint, versi tak cocok, dan referensi di
  luar daftar ditolak. Konfigurasi memuat referensi data yang dikenal, bukan nilai rahasia,
  path, nama modul Python, command, atau URL layanan. Duplikat instalasi bukan overwrite.
- `install` selalu dalam keadaan nonaktif. Perubahan memakai revisi saat ini; konflik tidak
  mengubah binding. Rollback memulihkan **konfigurasi** sebagai revisi baru, tidak mengaktifkan
  plugin. Run pin menyimpan revisi awalnya. Uninstall menyimpan tombstone dan riwayat;
  arsipkan database sebelum membuang riwayat yang masih diperlukan.
- Setiap perubahan binding dan pin baru mencatat aktor, role, operasi dan revisi dalam
  **transaksi SQLite yang sama**. Jika pencatatan gagal, perubahan juga gagal. Penolakan,
  konflik, no-op, dan replay tidak membuat catatan sukses baru. Audit baca-saja dibatasi
  ke auditor/admin pada project yang sama, dengan cursor per project dan maksimum 100 baris
  per halaman. Audit tidak menyimpan ID run, konfigurasi, payload atau isi fixture.
- Ini antarmuka operator lokal untuk direktori tepercaya, bukan layanan autentikasi multiuser.
  File baru dibuat dengan mode `0600`; symlink, file yang dapat ditulis akun lain, dan database
  lain yang berisi tabel tidak dipakai. Jangan mempercayakan direktori atau database input
  kepada pihak lain. API yang dipanggil melalui server wajib diberi principal dari host
  terautentikasi dan ACL project terdaftar. Jangan buat principal menggunakan role, project,
  atau identitas hasil klaim request.
- Host UI dapat membuka store milik operator dengan `PluginRegistry(path, access=controller,
  read_only=True)` dan memanggil `list(principal, project_id)`. `safe_dict()` menampilkan
  ID, jenis, versi, kapabilitas, status dan revisi, tidak menampilkan konfigurasi. Store
  tidak dipasang berarti **tidak tersedia**, bukan daftar kosong terverifikasi.
- Untuk menambah adaptor: implementasikan facade eksplisit yang mengeksekusi tepat satu
  operasi lokal yang ditinjau; daftarkan descriptor-nya di `mandor.plugins.catalog`.
  Panggil `registry.require(principal, project_id, plugin_id, capability)` **sebelum**
  mengakses data atau memanggil adaptor. Jangan berikan store, principal admin, atau
  callable host kepada manifest. Kapabilitas baca bukan izin mutasi, publikasi, atau rilis.
  Jalankan pengujian penolakan akses dan E2E dari wheel dengan fixture yang relevan.
- Hasil ini memvalidasi perilaku lokal sintetis, bukan staging, provider nyata, atau izin rilis.
