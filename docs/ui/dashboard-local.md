# Preview dashboard lokal (#72)

Dari root repo: `python -m http.server 8000 --bind 127.0.0.1 --directory ui/dashboard`.
Buka `http://127.0.0.1:8000`. Pilih **View state** untuk menampilkan
ready, stale, degraded/offline, empty, loading, error, atau permission denied.
Semua data adalah fixture. Tidak ada akun, provider, telemetri, atau operasi tulis.

Saat snapshot tersedia, gunakan **Filter tasks** dan **Previous/Next** untuk
menelusuri task. Dari kotak filter, tekan Tab lalu Enter untuk membuka detail
task pertama. Mode tanpa snapshot menghapus data, bukan menampilkan metrik nol
atau angka lama seolah-olah masih berlaku.

## Verifikasi dan bukti

Pada PR yang mengubah preview, job **Dashboard fixture QA** memuat halaman
melalui server loopback, memeriksa interaksi keyboard, filter/paginasi, status
fixture, error JS, dan overflow dokumen. Job menolak permintaan halaman ke
origin lain. Instalasi alat/browser CI terpisah dari runtime dashboard.

Unduh artifact `dashboard-fixtures-<run>-<attempt>` dari run yang lulus.
Manifest mencatat SHA checkout yang benar-benar diuji, versi Chromium, viewport,
dan daftar fixture. PNG desktop 1366×900 dan narrow 390×844 diambil dari render
browser, bukan mockup. Screenshot adalah **bukti lokal**, bukan persetujuan
visual oleh operator dan bukan hasil rehearsal staging.
Untuk mengulang: instal Playwright Python 1.56.0 dan browser Chromium untuk
versi tersebut, lalu jalankan
`python tools/check_dashboard_preview.py --output /tmp/mandor-dashboard-evidence`.

## Batas ReUI

Shell preview menggunakan HTML, JavaScript, dan CSS lokal dengan nama kelas
`reui-*`. Nama kelas itu bukan bukti bahwa komponen dari library ReUI yang
diminta sudah terintegrasi. Verifikasi/adopsi komponen ReUI aktual dan review
visual terhadap screenshot tetap diperlukan sebelum menyatakan #72 selesai.
#27 dan gate staging #12 tetap terpisah.
