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
typecheck, Chromium desktop (1366×900) dan narrow (390×844), tujuh kondisi
fixture, navigasi keyboard, filter, paginasi, dan penolakan request eksternal.
Unduh artifact run yang lulus untuk PNG dan manifest SHA checkout. Bukti ini
hanya hasil lokal/fixture, bukan persetujuan visual staging. Workflow browser
preview statis yang ada tetap terpisah dan tidak diubah.
