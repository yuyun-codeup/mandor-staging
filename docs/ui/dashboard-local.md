# Demo dashboard statis lama

Untuk dashboard ReUI Mandor saat ini, buka
[panduan preview pemilik](../owner-preview.md). Halaman di bawah ini adalah
demo lama yang dipertahankan untuk kompatibilitas, bukan titik masuk utama
atau paket uji pemilik.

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

Demo lama menggunakan HTML, JavaScript, dan CSS lokal dengan nama kelas
`reui-*`; demo ini bukan implementasi komponen ReUI aktual.
[Dashboard ReUI saat ini](../../ui/dashboard/reui-preview/README.md) memakai
komponen ReUI pada jalur fixture yang terverifikasi. #27/#72 selesai hanya
untuk fixture; rollout dan bukti staging #12/#53 tetap terpisah.
