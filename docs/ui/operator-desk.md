# Dashboard operator Mandor: database lokal

Dashboard ini membaca **satu project dari file SQLite Mandor yang sudah ada**. Pilihan yang dianjurkan: database disposable hasil backup SQLite yang dibuat dan disinkronkan operator di direktori tepercaya. Jangan gunakan database produksi. Tidak ada seed otomatis, login provider, koneksi internet saat runtime, perubahan skema, atau aksi tulis. Kalau ingin contoh tanpa database sendiri, jalankan [preview fixture](../owner-preview.md), bukan launcher ini.

**Arti read-only:** tidak ada penulisan logis ke row, skema atau config. Koneksi memakai `mode=ro` dan `PRAGMA query_only=ON`, bukan `immutable=1` yang bisa memberi pembacaan usang pada database aktif. SQLite sendiri masih dapat menggunakan atau membuat file pendamping `-wal`/`-shm` pada direktori writable. Jika perubahan filesystem apa pun tidak diizinkan, gunakan backup disposable di direktori lokal terpisah. Jangan menyalin hanya file utama database WAL yang masih terbuka: transaksi yang committed bisa masih ada di WAL. Gunakan [mekanisme backup SQLite](https://sqlite.org/backup.html); lihat [aturan WAL read-only SQLite](https://sqlite.org/wal.html#read_only_databases).

## Dari checkout bersih

Gunakan Python 3.11+, versi uv di `pyproject.toml`, dan Node 24/npm. Dari root repo:

```sh
uv sync --locked --python 3.11
(cd ui/dashboard/reui-preview && npm ci --ignore-scripts && npm exec --offline -- vite build --config vite.local.config.mjs)
uv run --locked python -m mandor.dashboard --database /path/to/existing.sqlite --project YOUR_PROJECT
```

Ganti path dan project dengan sumber yang **sudah ada**. Salin URL privat yang dicetak di terminal ke browser komputer yang sama. Host selalu `127.0.0.1`; port dipilih otomatis. Fragmen pembuka hanya berlaku untuk sesi tersebut; browser menghapus fragmen dari address bar dan mengirim pembuktian sesi hanya ke origin lokal yang sama. Jangan bagikan URL, menampilkan output launcher di log CI, membuka tunnel, menaruhnya di reverse proxy, atau menganggapnya otorisasi untuk server bersama. Gunakan aset hasil build tepercaya; UI ini untuk workstation satu operator, bukan servis multi-user.

**Cek:** Overview harus menunjukkan *Local SQLite*, peran yang dipilih, waktu observasi, dan jumlah record. Buka **Tasks**, filter status, pilih record atau ikuti **Related records**. Kalau project salah, tampil *Access is restricted*; bila DB bermasalah, tampil *Source unavailable*, bukan data contoh. Refresh mengambil pembacaan baru; observasi yang berumur lebih dari satu menit akan disembunyikan sampai diperbarui. Observasi kesehatan project mencantumkan waktu asli; ini bukan check provider. **Berhenti:** Ctrl+C di terminal; sesi dan semua handle lama gugur. Untuk pergantian project atau peran, hentikan dan jalankan baru. Role bawaan `operator` tidak boleh membaca audit; `--role auditor` hanya untuk OS operator yang memang berwenang membaca DB tersebut. Tidak ada pemilih role/project di browser.

**Tanpa build npm:** buka [Local operator desk E2E](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/local-operator-desk.yml) untuk revisi yang diuji, pilih artifact `mandor-operator-assets-<run>-<attempt>` dari **run hijau tepercaya**, lalu ekstrak di komputer lokal. Cocokkan `source-revision.txt` dengan SHA Python checkout yang dipakai dan verifikasi `MANIFEST.sha256` (Linux: `sha256sum -c MANIFEST.sha256`; macOS: `shasum -a 256 -c MANIFEST.sha256`). Teruskan `--assets /path/ke/folder-ekstrak`. Artefak ini berisi aset UI dan lisensi saja. Arsip `local-operator-desk-…` adalah screenshot dan manifest QA, bukan aplikasi. Jika artifact kedaluwarsa, bangun ulang dari checkout tepercaya.

Untuk wheel Python yang sudah dipasang, sertakan aset hasil build terpisah dengan `--assets /path/to/dist-local`. Wheel dan `uvx mandor` sendiri tidak menyertakan aplikasi browser. Build frontend memakai lockfile; melihat dashboard tidak memerlukan Node setelah aset tersedia.

## Peta kemampuan

| Bagian | Data yang benar-benar dibaca | Batas |
| --- | --- | --- |
| Overview & health | Jumlah terikat project/role, keterbacaan SQLite, observasi health bertimestamp bila ada | Bukan status staging, koneksi provider, atau lampu hijau rilis |
| Tasks, runs, steps, attempts | State, versi, timestamp tersedia, hubungan parent/child, generasi fencing | ID diganti handle sesi. Judul, identitas actor, path dan payload mentah tidak ditampilkan |
| Recovery, review, gate, publish | State/keputusan yang telah tersimpan, alasan terbatas, peran bila ada | Tidak bisa menyetujui, retry, atau menerbitkan |
| Audit, outbox, dead letters | Audit hanya untuk auditor/project admin; status pengiriman, waktu, jenis dan alasan aman | Tidak ada payload, secrets, target, branch, replay, maupun detail project lain |
| Workflow/config | Pin workflow yang dirujuk run, jumlah run, revisi config, pointer aktif | Bukan seluruh katalog global. Tidak menampilkan isi config atau mengubahnya |
| Plugin/Specify (opsional) | Bila penyimpanan terpasang eksplisit, binding terikat project dan hasil simulasi Specify yang cocok dengan run | Tidak ada plugin/autodiscovery dari browser; sumber tak terpasang **bukan** daftar kosong. Tidak ada eksekusi, kredensial, atau izin publish |

Tiap daftar terikat hak akses mendukung filter status, 12 record per halaman, detail stabil selagi sesi yang sama, serta penjelasan untuk hasil kosong/denied/expired. Hubungan task → run/publish, run → step/attempt/review/gate, dan step → attempt/review/gate ditelusuri lewat handle. Pemetaan ke data mentah tidak tersedia melalui HTTP. `--plugin-state` dan `--specify-state` menunjuk ke file registry lokal **yang sudah ada** dan dibuka read-only; Specify juga butuh registry plugin terpasang serta binding yang diizinkan. Data yang tidak tersedia/versi yang tidak cocok atau ditolak tidak diganti hasil simulasi.

## Reproduksi QA

```sh
uv sync --locked --group browser
uv run --frozen --no-sync python -m playwright install chromium
uv run --frozen --no-sync python tools/check_local_operator_desk.py --output ../mandor-desk-evidence
uv run --frozen --no-sync pytest tests/test_local_dashboard_app.py
```

Bangun aset terlebih dulu seperti di atas. [Local operator desk E2E](../../.github/workflows/local-operator-desk.yml) menjalankan launcher yang sama, memakai SQLite disposable dua project, browser Chromium dan peran nyata dari matriks lokal. Empat screenshot kurasi (320, 390, 820, 1366 CSS px) dibundel bersama SHA checkout, nomor run bila di CI, versi browser dan digest setiap PNG. Data uji **sintetis**, tetapi jalur SQLite → HTTP → browser benar-benar dieksekusi. Artefak ini bukan bukti staging/provider/go-live. Mode preview lama tetap tersedia terpisah, dan tidak disajikan oleh server ini.
