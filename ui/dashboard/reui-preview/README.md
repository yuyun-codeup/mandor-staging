# Preview integrasi ReUI (#72)

Preview kedua ini merender **Badge** dan **Alert** dari registry bebas ReUI
Keenthemes. Komponen yang dipakai, commit sumber, modifikasi import lokal dan
lisensi MIT dicatat di [src/vendor/reui](./src/vendor/reui/README.md). Shell
dan kontrol navigasi masih native; ini belum menggantikan preview statis di
`ui/dashboard/index.html` atau menutup #72.

## Menjalankan

Dari direktori ini dengan Node 24:

```bash
npm ci --ignore-scripts
npm run typecheck
npm run build
python -m http.server 8100 --bind 127.0.0.1 --directory dist
```

Buka `http://127.0.0.1:8100`. Pengunduhan dependensi diperlukan untuk build,
tetapi hasil build berjalan melalui loopback tanpa CDN, akun, registry runtime,
provider, telemetri, atau kredensial. Jangan arahkan ke data staging.

## Verifikasi

Job **ReUI component preview QA** menjalankan build dengan npm lockfile,
typecheck, Chromium desktop (1366×900) dan narrow (390×844), delapan kondisi
fixture, navigasi keyboard, filter, paginasi, dan penolakan request eksternal.
Unduh artifact run yang lulus untuk PNG dan manifest SHA checkout. Bukti ini
hanya hasil lokal/fixture, bukan persetujuan visual staging. Workflow browser
preview statis yang ada tetap terpisah dan tidak diubah.

Panel **Attention** membaca event fixture, bukan memasang peringatan tetap.
Pilih **Ready** untuk project berisi run dan task tanpa dead-letter. Pilih
**Dead-letter** untuk satu event yang perlu ditinjau; dari pemilih state tekan
Tab lalu Enter untuk membuka detail attempt. Mengganti state ke **Permission
denied** menghapus snapshot beserta detail. Tidak ada aksi retry atau mutasi.

**Queue summary** menghitung task yang menunggu, aktif, dan ditahan dari snapshot
sebelum filter diterapkan; task selesai tidak dihitung di antrean. Pada fixture
Ready terdapat satu task menunggu dan satu aktif. Pada fixture Dead-letter,
task yang sama ditahan untuk ditinjau. **Inspect run** dapat dipilih melalui
keyboard untuk melihat attempt, status, waktu mulai UTC, dan task terkait.
Buka judul task untuk melihat tahap antrean dan run yang ditautkan. Jika data
tidak tersedia atau akses ditolak, ringkasan dan detail tidak dirender.
Angka sintetis ini bukan metrik antrean staging.

**Outbox deliveries** menampilkan event, kanal, status, dan jumlah percobaan
dari snapshot sintetis. Pilih **Delivery status** untuk memfilter daftar tanpa
mengubah data. Fixture Ready hanya berisi baris delivered dan pending; fixture
Dead-letter menambah satu baris notifikasi yang gagal setelah tiga percobaan.
Tidak ada aksi retry atau data asli di panel ini. Mengganti fixture mereset
filter; ketika akses ditolak seluruh panel tidak dirender.

## Kontrak fixture audit v1

Panel **Project audit** membaca `src/audit-fixture.v1.json` saat build. Untuk
membandingkan dengan model kanonik, jalankan `python tools/dashboard_audit_fixture.py`
dari root repo setelah memasang paket lokal. Generator selalu memakai dua proyek
sintetis dalam SQLite in-memory; hanya ID audit, aksi, dan timestamp UTC dari
proyek terpilih yang masuk ke JSON. Actor dan payload tidak disalin. Tes pytest
membandingkan hasil generator dengan fixture yang dipakai Chromium. Bagian preview
lain masih memakai fixture tampilan sendiri; ini bukan koneksi backend atau staging.

Panel audit memfilter snapshot per proyek berdasarkan aksi sebelum membaginya
menjadi halaman dua baris dalam urutan model. Perubahan filter atau state
mengatur ulang halaman. Paginasi hanya mencakup snapshot fixture yang tersedia,
bukan klaim paginasi database produksi. Saat akses ditolak, tabel dan kontrol
tidak dirender. CI Chromium memeriksa perpindahan halaman dan reset tersebut.

Generator audit mengisi basis data sementara, mengaktifkan mode baca-saja SQLite,
lalu meminta query `audit` lewat `LocalTransport` dan `ApplicationBoundary`.
Proyeksi hanya menerima baris audit proyek sintetis yang ditetapkan. Kegagalan
query atau scope yang tidak cocok menghentikan ekspor tanpa snapshot parsial.
Browser tetap memakai JSON saat build; tidak ada endpoint staging atau klaim
autentikasi produksi. Filter dan paginasi tetap bekerja pada snapshot tersebut.

## Daftar run dari query lokal

Panel **Project runs** memakai `src/runs.v1.json`. Jalankan
`python tools/dashboard_runs_fixture.py` untuk membuat ulang snapshot dari SQLite
in-memory. Generator hanya membaca `run_id`, `workflow_id`, dan `state` melalui
query `runs` setelah mengaktifkan mode baca-saja. Baris diurutkan menurut ID,
bukan waktu. Query yang gagal, salah proyek, atau melebihi batas 16 run ditolak.
Status run bersumber dari enum run; insiden pada attempt tidak mengubah status
run menjadi UNKNOWN. Waktu mulai, ID attempt, dan relasi task di panel detail
adalah konteks sintetis UI terpisah, bukan keluaran query tersebut.
