# Mandor

Mandor adalah control plane untuk mengoordinasikan task, runner, review, dan
recovery. Repositori publik ini berisi implementasi, tes, dan dokumentasi Mandor.
Mulai dari [roadmap publik #2](https://github.com/yuyun-codeup/mandor-staging/issues/2)
untuk melihat cakupan pekerjaan.

## Mulai uji dengan provider sendiri

Ikuti [panduan uji satu task dengan provider asli](docs/qa/owner-provider-journey.md). Dari checkout Mandor, periksa instalasi lebih dulu:

```sh
uv run --locked mandor owner-test doctor
```

Perintah ini **tidak menghubungi provider atau menimbulkan biaya**. Setelah siap, pilih satu provider: Codex CLI untuk review baca-saja, Claude Code untuk usulan unit test, atau xAI/Grok untuk review. Anda menentukan repo sandbox, issue, berkas, revisi, reviewer, izin berbagi dan batas biaya. [Matriks per fitur](docs/qa/sandbox-owner-acceptance.md) membedakan apa yang dapat dijalankan sekarang dari bukti yang baru muncul setelah Anda mengujinya sendiri.

Tidak ingin build frontend? Pada run **push ke main** dengan SHA yang Anda pilih di [Sandbox owner acceptance](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/sandbox-owner-qa.yml), unduh `mandor-owner-uat-…`. Isinya wheel + ReUI yang diuji bersama, manifest SHA-256, `MULAI.md` dan `UJI-PROVIDER.md`, bukan rekaman akun atau kredensial. Rilis, publish, dan deploy tetap **HOLD**.

## Dashboard operator lokal

[Panduan dashboard ReUI](docs/ui/operator-desk.md) membuka project dari backup SQLite Mandor yang sudah tersegel (bukan database live): mulai dengan overview, lalu telusuri task, run, review dan audit sesuai peran. Tidak ada perubahan data atau akses provider. Belum punya database? [Buat snapshot contoh](docs/ui/operator-desk.md#coba-tanpa-database-sendiri) untuk mencoba launcher yang sama.

## Buka preview ReUI (data sintetis)

[Panduan preview pemilik](docs/owner-preview.md) menunjukkan cara build dari
checkout dan membuka dashboard interaktif read-only di **http://127.0.0.1:8765/**.
Coba overview, detail task/run, review/publish, serta audit/outbox/dead letter
dengan data sintetis. Aksi yang memerlukan otorisasi dinonaktifkan.

Jika ingin melewati build, buka workflow
[Owner fixture preview QA](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/owner-preview-qa.yml).
Pada run yang hijau untuk commit yang diinginkan, pilih **`mandor-owner-preview-*`**,
ZIP yang berisi dashboard dan launcher. Unduhan CI dapat kedaluwarsa; jika tidak
tersedia, ikuti langkah build lokal di panduan.

## Jalankan paket uji sintetis

[Panduan dan matriks 18 grup uji](docs/qa/owner-feature-pack.md) memuat setup untuk
Linux/macOS dan pilihan uji per fitur. Setelah setup, dari checkout bersih:

```sh
uv run --locked --group browser python tools/run_owner_feature_tests.py --report ../mandor-feature-report.json --evidence-dir ../mandor-owner-evidence
```

Workflow [Owner feature test pack](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/owner-feature-pack.yml)
menyimpan **`mandor-owner-feature-pack-*`**, arsip **laporan JSON dan empat PNG bukti ReUI**, bukan ZIP
preview yang bisa dijalankan. Laporan mencatat SHA, run ID, grup yang
lulus/gagal/dilewati, dan gate yang masih pending. Bila artefak sudah kedaluwarsa,
jalankan ulang perintah lokal; matriks tetap tersedia di repositori.

[Uji distribusi dengan uv](docs/qa/uv-distribution-e2e.md) memeriksa CLI dari checkout terkunci
dan wheel lokal lewat `uvx`. Smoke ini dapat dijalankan sendiri; paket 18 grup memakainya kembali bersama uji workflow Specify dari byte wheel yang sama.

## Staging, provider nyata, dan rilis: HOLD

HOLD adalah status **bukti dan keputusan rilis**, bukan perintah untuk melewatkan preflight atau menunda pengujian lokal yang independen.

[#27](https://github.com/yuyun-codeup/mandor-staging/issues/27) dan
[#72](https://github.com/yuyun-codeup/mandor-staging/issues/72) selesai untuk
dashboard **fixture**. Preview dan CI hijau tidak membuktikan rollout dashboard,
rehearsal staging [#12](https://github.com/yuyun-codeup/mandor-staging/issues/12)
dan [#53](https://github.com/yuyun-codeup/mandor-staging/issues/53), atau
uji provider nyata [#13](https://github.com/yuyun-codeup/mandor-staging/issues/13).
Bukti ini tidak memberi izin merge/publish produksi atau deployment. Lihat
[panduan readiness](docs/production-readiness.md) untuk syarat dan sign-off terpisah.

## Plugin lokal

Lihat [panduan plugin](docs/plugins.md) untuk menemukan, memasang, memakai, dan me-rollback
adaptor bawaan menggunakan `uv run --locked mandor plugins` atau wheel lokal via `uvx`.

**Orca (opsional):** jalankan `uv run --locked mandor orca demo` untuk simulasi
tanpa desktop. Lihat [integrasi Orca baca-saja](docs/integrations/orca.md) untuk
mengikat proyek, mengimpor snapshot worktree, dan memeriksa batas uji runtime.

[Workflow Specify/Spec Kit](docs/specify-workflows.md): impor definisi lokal, lihat setiap
langkah, dan uji pause/resume tanpa menjalankan agen atau memerlukan provider.

## Development

Dari root checkout, gunakan Python 3.11 dan versi uv yang dipin di `pyproject.toml`:

```sh
uv sync --locked --python 3.11
uv run --locked mandor smoke
uv run --locked python -m mandor smoke
uv run --locked python -m pytest
uv run --locked ruff check .
```

Nama distribusi, perintah CLI, dan modul Python sama: `mandor`. Untuk pindah dari
preview lama atau menjalankan wheel tanpa checkout, ikuti [panduan migrasi dan uji
distribusi](docs/qa/uv-distribution-e2e.md#migrasi-dari-preview-lama).

Tes inti menggunakan fixture tanpa akun provider atau kredensial. Instalasi
dependensi dilakukan terpisah dari eksekusi fitur.

## Pengamatan sandbox GitHub milik operator

`mandor sandbox` membaca **satu run GitHub Actions yang operator jalankan sendiri**. Tidak ada fallback ke fixture, dispatch, merge, publish, atau persetujuan rilis. Penyiapan lokal dan validasi konfigurasi tidak memerlukan token atau jaringan. Contoh Linux/macOS dari checkout:

```sh
pilot=$(mktemp -d)
uv run --locked mandor sandbox init --config "$pilot/config.json"
# Edit config.json sebelum melanjutkan.
uv run --locked mandor sandbox doctor --config "$pilot/config.json"
```

Isi `project_id`, `owner`, `repo`, `repository_id` (ID numerik), `workflow_id` (ID numerik), `branch` dan `head_sha` (40 digit heksadesimal dari revisi sandbox yang kamu periksa). Jangan masukkan alamat API, URL webhook, token, atau secret ke JSON. `doctor` hanya memeriksa bentuk input, **bukan** bukti akses atau kesiapan staging.

Pada repo sandbox terisolasi dan setelah otorisasi yang sesuai, siapkan workflow penerimaan di `.github/workflows/mandor-sandbox-acceptance.yml`, lalu jalankan secara manual dari GitHub Actions pada branch dan revisi yang disetujui. Salin ID run dan nomor attempt dari run tersebut. Siapkan `MANDOR_GITHUB_TOKEN` melalui pengelola secret pada sesi lokal pengguna, terbatas ke repository sandbox dengan metadata, Contents dan Actions **read**. Jangan taruh token di baris perintah, issue, atau chat. Perintah ini membaca target lewat HTTPS, tidak memulai workflow:

```sh
uv run --locked mandor sandbox observe --config "$pilot/config.json" \
  --run-id "$RUN_ID" --attempt "$ATTEMPT" --allow-network \
  --evidence "$pilot/observation-1.json"
```

Gunakan wheel dari revisi yang sama di luar checkout: ganti `uv run --locked mandor` dengan `uvx --offline --from /path/to/mandor.whl mandor` (gunakan nama wheel yang sesungguhnya). Gunakan direktori lokal privat. File keluaran baru dengan izin `0600` tidak menimpa file lama. Jika run baru mulai, ulangi pada ID/attempt yang sama dengan nama keluaran baru; sesuaikan attempt secara eksplisit bila operator melakukan rerun. Kode keluar `0` untuk sukses, `3` untuk pending/running/unknown, `1` untuk gagal atau error pembacaan, `2` untuk argumen/izin jaringan yang belum diberikan. Laporan hanya untuk inspeksi, tidak mengotorisasi deployment, pilot lain atau rilis, dan tidak membuktikan siapa yang menyimpan file. Jangan unggah laporan sandbox ke issue publik.

Saat `invalid_installation_token`/`access_denied`, periksa masa berlaku token instalasi GitHub App dan izin baca pada repo terpilih; jangan cetak token. Untuk `rate_limited`/`transport_timeout`, tunggu lalu ulangi pembacaan run yang sama. Untuk `repository_mismatch`, `commit_mismatch`, `run_changed`, `run_identity_mismatch` atau bukti job/step yang tidak cocok, **berhenti**, cocokkan target dan workflow secara manual; jangan longgarkan validasi atau memulai run kedua otomatis.

## Uji coding agent dengan Codex CLI

[Panduan review berkas terpilih](docs/operations/codex-review.md) menjelaskan `mandor codex plan`, pengiriman satu blob Git hanya atas persetujuan pemilik, dan cara membaca saran Codex secara privat. CI memakai binary resmi dengan respons terkendali, bukan akun atau model berbayar. Ini profil review tanpa edit otomatis, bukan persetujuan rilis.
