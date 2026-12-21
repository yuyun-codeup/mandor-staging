# Coba Mandor secara lokal

Paket ini untuk uji pemilik lewat checkout bersih. Dashboard memakai data Mandor
sintetis, tidak mengakses provider, dan tidak mengubah data atau meminta
kredensial. Ini **bukan rilis, deployment, atau bukti staging**.

## 1. Build dari Git lalu buka dashboard

Perlu Git, Python 3.11+ dengan modul `venv`, serta Node 24 dan npm. Build
mengunduh dependensi Python build dan npm; browser tidak membutuhkan internet
setelah paket selesai. Jalur ini diuji di runner GitHub Ubuntu; screenshot CI
menggunakan Chromium. Dari root checkout:

```bash
python3 tools/build_owner_preview.py --output ../mandor-owner-preview
python3 ../mandor-owner-preview/serve_owner_preview.py
```

Buka **http://127.0.0.1:8765/**. Server selalu hanya mendengarkan loopback IPv4;
jangan pasang tunnel, proxy publik, atau ubah binding. Bila port dipakai, coba
`python3 ../mandor-owner-preview/serve_owner_preview.py --port 8766` dan buka
URL yang dicetak. Jangan membuka `site/index.html` melalui `file://`.

Builder menggunakan file yang sudah di-commit pada **Git HEAD**, bukan perubahan
lokal atau file rahasia yang belum di-commit. Instalasi, generator fixture Python,
typecheck dan build npm berjalan di direktori sementara. Output yang sudah ada
tidak ditimpa; jika build gagal, tidak ada bundle setengah jadi di lokasi tujuan.

### Jika memakai bundle CI

Di tab Actions repo, buka run **Owner fixture preview QA** yang hijau pada
commit yang ingin diuji. Unduh artifact `mandor-owner-preview-*`, ekstrak ke
folder baru, lalu jalankan `python3 serve_owner_preview.py` dari dalam folder
tersebut. Paket ini tidak butuh npm, Git, akun Mandor, atau koneksi provider
ketika sudah diekstrak. Gunakan `python3 serve_owner_preview.py --check` untuk
memeriksa manifest sebelum membuka server.

Paket memuat `site/` (aset build), `site/licenses/reui-MIT.txt`, notice library
dari dependensi NPM terpasang, panduan ini, launcher, dan manifest versi
Python/Node/npm, SHA sumber dan sha256 setiap file. Bandingkan SHA manifest
dengan commit di run Actions yang dipilih. Checksum menemukan file rusak/berubah,
bukan pengganti tanda tangan rilis atau sumber unduhan yang tepercaya.

## 2. Checklist eksplorasi

| Area | Coba | Hasil yang diharapkan dari fixture |
| --- | --- | --- |
| Dashboard overview | Pilih **Ready**, lalu **Dead-letter** | Ready punya run; insiden menunjukkan UNKNOWN, dead-letter, dan p95 sintetis di atas budget. |
| Detail task/run | Buka **Task and run detail** lalu pilih `run_recovery` pada kondisi insiden | Timeline, korelasi, lease kedaluwarsa dan fence generation terlihat; tidak ada aksi reconcile. |
| Review/publish | Buka **Review and publish** pada kondisi insiden | Reviewed head, approval gate, brake aktif dan target drift tampil. Approve/publish nonaktif. |
| Audit/outbox | Buka **Audit, outbox and dead letters**; cari `corr_recovery`, ganti sort/page, lalu pilih role **Worker** | Audit mengikuti filter dan urutan, role Worker tidak melihat audit, delivery/dead-letter tetap diagnostic read-only. |
| Kondisi kosong/gagal | Coba **Loading**, **Empty**, **Error**, **Stale**, **Permission denied** dan **Degraded / offline** | Status berlabel; saat akses ditolak tidak ada record proyek yang tersisa. |

Untuk mencoba runtime dan adapter Mandor di luar smoke UI, dari checkout
gunakan [langkah development dan pytest/Ruff](https://github.com/yuyun-codeup/mandor-staging/blob/main/README.md#development) dan [roadmap #2](https://github.com/yuyun-codeup/mandor-staging/issues/2).
Smoke yang membawa bundle hanya menjalankan launcher, overview/review,
penolakan akses fixture dan penolakan bundle rusak. Itu **bukan** pembuktian
semua workflow, storage, provider, peran, atau kemampuan Mandor. Untuk uji
tampilan yang lebih luas lihat [matriks ReUI](https://github.com/yuyun-codeup/mandor-staging/blob/main/ui/dashboard/reui-preview/README.md)
dan workflow **ReUI component preview QA**. Bukti smoke tersimpan terpisah
sebagai `mandor-owner-smoke-*` (PNG dan manifest smoke).

## 3. Berhenti, reset, atau perbaiki paket

- **Berhenti:** tekan Ctrl+C di terminal launcher. Server tidak meninggalkan
  layanan background.
- **Reset tampilan:** reload tab untuk kembali ke Overview/Ready dan role
  fixture awal. Tidak ada database yang ditulis oleh browser.
- **Reset bundle:** hentikan server dan build ke lokasi baru atau ekstrak ulang
  artifact ke folder kosong. Jangan mencampur dua versi. Jika manifest hilang,
  checksum berbeda, file ekstra ikut masuk, atau lisensi hilang, launcher
  menolak start; jangan edit manifest. Untuk build yang gagal sebelum output
  dibuat, periksa versi tool dan koneksi registry build, lalu ulangi ke tujuan
  yang belum ada.
- **Batas staging:** tidak ada data nyata, provider, endpoint cloud, SSH,
  kredensial, atau rilis. Rehearsal staging, sign-off dan provider end-to-end
  dilacak terpisah di [#12](https://github.com/yuyun-codeup/mandor-staging/issues/12)
  dan [#13](https://github.com/yuyun-codeup/mandor-staging/issues/13).
