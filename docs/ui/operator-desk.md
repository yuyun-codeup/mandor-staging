# Dashboard operator Mandor: database lokal

Dashboard ini membaca **satu project dari backup SQLite Mandor yang nyata, lokal dan tersegel**. Ini mode snapshot, bukan monitor database live. Launcher tidak membuat data, tidak punya fallback fixture, serta tidak mengubah skema atau menjalankan provider. Gunakan [SQLite contoh sintetis](#coba-tanpa-database-sendiri) untuk menguji launcher yang sama sebelum membuka backup sendiri.

## Hasil uji sandbox tanpa database

Untuk meninjau laporan GitHub Actions milik operator tanpa data contoh atau SQLite, ikuti [mode observasi dan matriks uji pemilik](../qa/sandbox-owner-acceptance.md).

## Coba tanpa database sendiri

Di Linux/macOS, dari root checkout Mandor yang bersih. Siapkan uv dan Python 3.11+:

```sh
uv sync --locked --python 3.11
DEMO_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/mandor-sample.XXXXXX")"
uv run --locked python -m mandor.dashboard.sample --output-dir "$DEMO_ROOT/desk"
```

Perintah terpisah ini hanya membuat **direktori baru** mode `0700` di dalam folder milikmu
yang tidak writable oleh group/orang lain. Isinya satu file `operator-sample.sqlite` mode
`0400`, diformat rollback-journal dan tanpa file pendamping. Jangan membuat `desk`
terlebih dulu. Perintah menolak path yang sudah ada, tidak menerima database/kredensial,
dan tidak membaca atau mengubah data milikmu. Bila ingin mengulang, buat `DEMO_ROOT` baru.

**Aset untuk SHA yang sama.** Gunakan Node 24/npm untuk build dari checkout yang sama:

```sh
(cd ui/dashboard/reui-preview && npm ci --ignore-scripts && npm exec --offline -- vite build --config vite.local.config.mjs)
ASSETS="$PWD/ui/dashboard/reui-preview/dist-local"
```

Tanpa npm, unduh ZIP `mandor-operator-assets-<run>-<attempt>` dari run hijau tepercaya pada
[Local operator desk E2E](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/local-operator-desk.yml).
Jangan pilih ZIP `local-operator-desk-…`: itu hanya screenshot dan bukti QA. Ekstrak ZIP aplikasi,
atur `ASSETS` ke direktori yang berisi `local.html`, lalu jalankan kedua pemeriksaan ini dari
root checkout sebelum melanjutkan:

```sh
ASSETS="/path/ke/folder-ekstrak"
test "$(cat "$ASSETS/source-revision.txt")" = "$(git rev-parse HEAD)" &&
  (cd "$ASSETS" && shasum -a 256 -c MANIFEST.sha256)
```

Di Linux dapat memakai `sha256sum -c MANIFEST.sha256`. Jika SHA tidak cocok, checksum gagal,
atau ZIP kedaluwarsa, gunakan checkout dan artefak yang cocok atau build dari checkout.

```sh
uv run --locked python -m mandor.dashboard \
  --database "$DEMO_ROOT/desk/operator-sample.sqlite" \
  --project preview-local --role auditor --assets "$ASSETS"
```

Buka URL privat dari terminal di browser komputer yang sama. **Overview** menampilkan
snapshot SQLite sungguhan dengan **data buatan**, termasuk attempt `Unknown`, review,
recovery, audit, dan revisi config. Coba filter dan navigasi detail. Ganti project menjadi
nama yang tidak ada untuk memeriksa *Access is restricted* tanpa isi. Tidak ada plugin
atau Specify yang terpasang pada snapshot ini, tidak ada akses provider, dan ini bukan
bukti staging atau izin rilis. Preview berbasis fixture lama tetap [terpisah](../owner-preview.md).

Tekan Ctrl+C untuk berhenti. Hapus hanya sample yang baru dibuat jika sudah tidak diperlukan:

```sh
rm "$DEMO_ROOT/desk/operator-sample.sqlite"
rmdir "$DEMO_ROOT/desk" "$DEMO_ROOT"
```


## Coba ReUI + Specify dalam satu preview

Untuk mencoba **empat tampilan ReUI bersama simulasi Specify yang project-bound**, buat tiga
store sintetis baru. Jangan membuat direktori tujuan lebih dulu:

~~~~sh
DEMO_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/mandor-joined.XXXXXX")"
uv run --locked python -m mandor.dashboard.joined_sample --output-dir "$DEMO_ROOT/joined"
~~~~

Perintah ini hanya membuat direktori baru mode `0700` dengan tiga file mode `0400`:

- `core.sqlite`: project dan run sintetis yang sama dengan store lain;
- `plugins.sqlite`: registry terpisah dengan plugin `specify` **enabled**;
- `specify.sqlite`: workflow Spec Kit yang terikat pada run `private-paused-run`, berhenti di
  gate `review-spec` dengan keputusan `HOLD`.

Semua file berformat rollback-journal, tanpa `-wal`, `-shm` atau `-journal`, dan tidak ada
file atau symlink yang sudah ada yang boleh ditimpa. Data ini `synthetic-local-only`; tidak
ada provider, network, credential, agent, shell, publish atau deploy. Fake evidence ini bukan
bukti staging atau izin rilis.

Gunakan **aset UI yang dibangun dari SHA yang sama** dengan checkout Python. Untuk build dari
checkout tersebut:

~~~~sh
(cd ui/dashboard/reui-preview && npm ci --ignore-scripts && \
  npm exec --offline -- vite build --config vite.local.config.mjs)
ASSETS="$PWD/ui/dashboard/reui-preview/dist-local"
test "$(cat "$ASSETS/source-revision.txt")" = "$(git rev-parse HEAD)" &&
  (cd "$ASSETS" && shasum -a 256 -c MANIFEST.sha256)
~~~~

Atau unduh ZIP aplikasi `mandor-operator-assets-<run>-<attempt>` dari run hijau tepercaya,
bukan arsip screenshot `local-operator-desk-…`; cocokkan `source-revision.txt` dan
`MANIFEST.sha256` sebelum dipakai. Wheel Python dan aset browser adalah artefak terpisah,
tetapi keduanya harus berasal dari SHA aplikasi yang sama.

Jalankan launcher dengan ketiga store secara eksplisit:

~~~~sh
uv run --locked python -m mandor.dashboard \
  --database "$DEMO_ROOT/joined/core.sqlite" \
  --plugin-state "$DEMO_ROOT/joined/plugins.sqlite" \
  --specify-state "$DEMO_ROOT/joined/specify.sqlite" \
  --project private-owner-scope --role operator --assets "$ASSETS"
~~~~

`--plugin-state` dan `--specify-state` hanya membaca salinan tersegel yang dipilih operator.
Jika registry disabled, project/run berbeda, atau salah satu binding tidak cocok, hasil
Specify disembunyikan fail-closed; dashboard tidak mengganti data dengan fixture lain.
Tampilan Specify yang muncul hanya simulasi enam langkah; gate tetap `HOLD` dan
`publish_authorized=false`. Hentikan dengan Ctrl+C. Hapus hanya direktori baru yang dibuat:

~~~~sh
rm "$DEMO_ROOT/joined/"*.sqlite
rmdir "$DEMO_ROOT/joined" "$DEMO_ROOT"
~~~~

## Siapkan backup, bukan database live

1. Siapkan **salinan baru dan konsisten** dengan prosedur backup operator, misalnya [SQLite Online Backup API](https://sqlite.org/backup.html), ke direktori privat (mode 0700) milikmu. Jangan menyalin file utama dari database live memakai `cp`: transaksi committed bisa masih berada di [WAL](https://sqlite.org/wal.html#read_only_databases). Jangan menghapus file pendamping untuk memaksa kelulusan.
2. **Hanya pada hasil backup baru yang sudah ditutup** (bukan sumber aplikasi), gunakan SQLite untuk menormalkan ke rollback-journal lalu menutupnya. Contoh berikut memakai path privat yang sengaja berbeda dari database asal:

   ```sh
   sqlite3 "$HOME/mandor-snapshots/candidate.sqlite" 'PRAGMA journal_mode=DELETE;'
   chmod 0400 "$HOME/mandor-snapshots/candidate.sqlite"
   ```

   Pastikan backup benar-benar ada sebelum memakai perintah ini. Direktori tidak boleh writable oleh group/other. Jangan gunakan symlink/hardlink. Untuk registry plugin/Specify opsional lakukan persiapan identik pada salinan terpisah.
3. Launcher menolak file writable, header WAL, serta `-wal`, `-shm` atau `-journal` (sekalipun kosong). Hanya file rollback-format yang tersegel dibuka dengan `mode=ro&immutable=1` dan `query_only`. Identitas/generasi file diperiksa sebelum dan sesudah pembacaan. Tidak ada file pendamping atau penulisan logis pada sumber; metadata waktu akses tetap mengikuti filesystem OS. Bila backup berubah/diganti, sesi tidak beralih diam-diam. Tutup server lalu buka sesi baru untuk backup baru. Model ini untuk operator lokal tepercaya, **bukan** sandbox terhadap pemilik filesystem yang bermusuhan.

## Dari checkout bersih

Gunakan Python 3.11+, versi uv di `pyproject.toml`, dan Node 24/npm. Dari root repo:

```sh
uv sync --locked --python 3.11
(cd ui/dashboard/reui-preview && npm ci --ignore-scripts && npm exec --offline -- vite build --config vite.local.config.mjs)
uv run --locked python -m mandor.dashboard --database "$HOME/mandor-snapshots/candidate.sqlite" --project YOUR_PROJECT
```

Ganti path dan project dengan **backup tersegel** dan project yang benar. Salin URL privat yang dicetak di terminal ke browser komputer yang sama. Host selalu `127.0.0.1`; port dipilih otomatis. Fragmen pembuka hanya berlaku untuk sesi tersebut; browser menghapus fragmen dari address bar dan mengirim pembuktian sesi hanya ke origin lokal yang sama. Jangan bagikan URL, menampilkan output launcher di log CI, membuka tunnel, menaruhnya di reverse proxy, atau menganggapnya otorisasi untuk server bersama. Gunakan aset hasil build tepercaya; UI ini untuk workstation satu operator, bukan servis multi-user.

**Cek:** Overview harus menunjukkan *Local SQLite*, peran yang dipilih, waktu observasi, dan jumlah record. Buka **Tasks**, filter status, pilih record atau ikuti **Related records**. Kalau project salah, tampil *Access is restricted*; bila DB bermasalah, tampil *Source unavailable*, bukan data contoh. Refresh membaca ulang **backup yang sama**, tidak mengambil data terbaru dari sistem asal. Waktu “Read” adalah waktu pembacaan, bukan waktu pengambilan backup. Setelah satu menit, isi disembunyikan sampai dibaca ulang. Observasi kesehatan project mencantumkan waktu asli; ini bukan check provider. **Berhenti:** Ctrl+C di terminal; sesi dan semua handle lama gugur. Untuk pergantian project atau peran, hentikan dan jalankan baru. Role bawaan `operator` tidak boleh membaca audit; `--role auditor` hanya untuk OS operator yang memang berwenang membaca DB tersebut. Tidak ada pemilih role/project di browser.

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

Tiap daftar terikat hak akses mendukung filter status, 12 record per halaman, detail stabil selagi sesi yang sama, serta penjelasan untuk hasil kosong/denied/expired. Hubungan task → run/publish, run → step/attempt/review/gate, dan step → attempt/review/gate ditelusuri lewat handle. Pemetaan ke data mentah tidak tersedia melalui HTTP. `--plugin-state` dan `--specify-state` menunjuk ke salinan registry lokal **yang sudah tersegel** dan dibuka read-only; Specify juga butuh registry plugin terpasang serta binding yang diizinkan. Data yang tidak tersedia/versi yang tidak cocok atau ditolak tidak diganti hasil simulasi.

## Reproduksi QA

```sh
uv sync --locked --group browser
uv run --frozen --no-sync python -m playwright install chromium
uv run --frozen --no-sync python tools/check_local_operator_desk.py --output ../mandor-desk-evidence
uv run --frozen --no-sync pytest tests/test_local_dashboard_app.py tests/test_dashboard_sample.py
```

Bangun aset terlebih dulu seperti di atas. [Local operator desk E2E](../../.github/workflows/local-operator-desk.yml) menjalankan launcher yang sama, membuat database disposable dua project dengan perintah sample yang sama, lalu memakai Chromium untuk memeriksa cakupan peran, penolakan project yang tidak ada, dan nama/mode/isi sumber tetap utuh. Empat screenshot kurasi (320, 390, 820, 1366 CSS px) dibundel bersama SHA checkout, nomor run bila di CI, versi browser dan digest setiap PNG. Data uji **sintetis**, tetapi jalur SQLite → HTTP → browser benar-benar dieksekusi. Artefak ini bukan bukti staging/provider/go-live. Mode preview lama tetap tersedia terpisah, dan tidak disajikan oleh server ini.
