# Plugin lokal Mandor

Plugin adalah kemampuan adaptor yang **sudah termasuk di wheel yang ditinjau**. Perintah
`install` hanya mendaftarkan konfigurasi pada satu project. Tidak ada unduhan, pemuatan
modul dari paket pihak ketiga, eksekusi shell, atau pencarian otomatis di lingkungan Python.
Untuk lifecycle registry (catalog, install, enable, pin, disable), tidak diperlukan akun, token, atau koneksi provider. Hanya invokasi explicit adaptor live di bawah yang melakukan I/O eksternal.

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


## Plugin provider dari wheel, tanpa menulis kode

Empat plugin operasional memakai adaptor asli yang sama dengan CLI langsung: `github-actions` mengamati run yang sudah dilakukan operator; `codex-cli` dan `grok` menghasilkan review satu file terpilih; `claude-code` mengusulkan unit test untuk satu file Python. Tiga operasi coding dapat dikenai biaya. Pilih satu, jangan mengirim file ke tiga provider kecuali memang ingin melakukannya. Katalog ini **tertutup**: nama executable, perintah shell, endpoint, modul Python atau token tidak boleh disisipkan melalui manifest. `fake-tracker` tetap fixture. Orca dan Specify juga punya CLI terpisah; jangan tafsirkan keberadaan manifest sebagai dukungan invoke live untuk keduanya.

Dari direktori tepercaya dan wheel lokal yang dihasilkan oleh `uv build --wheel` pada revisi yang sudah dipilih:

```sh
PRIVATE=$(mktemp -d)
WHEEL=/path/absolut/ke/mandor-...-py3-none-any.whl   # nama wheel yang sebenarnya
m() { uvx --offline --from "$WHEEL" mandor "$@"; }
p() { m plugins --db "$PRIVATE/plugins.db" --project pilot "$@"; }
m plugins catalog
m plugins profile github-actions
m plugins profile codex-cli
p install github-actions --ref mode_ref=policy://operator/consent
p enable github-actions --expected 1
p pin github-actions --run pilot-actions
p install codex-cli --ref mode_ref=policy://operator/consent
p enable codex-cli --expected 1
p pin codex-cli --run pilot-review
```

Tidak satu pun perintah di atas memulai proses provider, membaca kunci, mengirim file atau memicu tagihan. `--revision` di bawah harus persis revisi aktif yang dipin untuk project + run. Registry SQLite v1/v2 dapat dibaca tanpa migrasi; pembukaan tulis pertama memigrasi atomik ke v3, menjaga revisi, pin dan audit lama. Simpan backup lokal jika masih perlu memakai Mandor versi lama.

**GitHub.** Ikuti [konfigurasi dan izin GitHub](../README.md#pengamatan-sandbox-github-milik-operator). Isikan project `pilot` pada config, repo/workflow ID numerik, SHA dan branch yang Anda periksa. Jalankan sendiri workflow di sandbox; pastikan token instalasi baca-saja di sesi lokal hanya berlaku untuk target tersebut. Baca run (bukan dispatch):

```sh
p invoke github-actions --run pilot-actions --revision 2 \
  --config "$PRIVATE/config.json" --run-id "$RUN_ID" --attempt "$ATTEMPT" \
  --allow-network --evidence "$PRIVATE/observation.json"
```

Output berisi `admission` (project, run, revisi dan hash target) serta `receipt` yang sama dengan isi evidence native. Poll lagi dengan *target persis sama* ke file evidence baru; exit 3 berarti belum ada konfirmasi sukses. Pergantian target pada run yang sama ditolak.

**Codex.** Siapkan runtime Linux/Docker, arsip resmi dan kunci khusus sesuai [panduan native](operations/codex-review.md); lihat juga jalur Linux VM untuk macOS. Pastikan file di commit dan digest yang dipilih aman untuk dibagikan. Cek plan lokal, baca batas biaya, baru jalankan dengan persetujuan:

```sh
m codex plan --project pilot --run-key pilot-review --checkout "$CHECKOUT" \
  --commit "$COMMIT" --file "$FILE" --sha256 "$FILE_SHA256" --model "$MODEL"
p invoke codex-cli --run pilot-review --revision 2 --checkout "$CHECKOUT" \
  --commit "$COMMIT" --file "$FILE" --sha256 "$FILE_SHA256" --model "$MODEL" \
  --archive "$CODEX_ARCHIVE" --state-dir "$PRIVATE/codex" \
  --allow-provider --share-file --accept-cost
m codex receipt --project pilot --run-key pilot-review --state-dir "$PRIVATE/codex" \
  --output "$PRIVATE/review.txt"
```

Periksa teks review dan SHA-256 artefak sendiri; teks tidak dijalankan atau diterapkan. Registry tidak mencatat byte file/kredensial. Saat sukses, `receipt.source=owner_codex_cli`, `state=review_pending`, dan hash output berasal dari jalur native. Setiap admission dikomit sebelum I/O. Kegagalan sistem bisa meninggalkan admission tanpa bukti hasil. Jika diulang, plugin Codex **hanya** membaca receipt historis, bukan mengirim permintaan ulang. Jika `unknown` atau receipt belum ditemukan, periksa state privat dan konsumsi akun; jangan membuat run baru secara membuta. Izin, biaya, dan kegagalan tidak disembunyikan dengan fallback ke fixture.

```sh
p disable codex-cli --expected 2
p snapshot codex-cli --run pilot-review    # catatan historis, BUKAN izin pakai
p configure github-actions --expected 2 --ref mode_ref=policy://operator/offline
p rollback github-actions --expected 3 --to 2
p audit
p admission github-actions --run pilot-actions  # admission historis, bukan bukti provider
```

Rollback mengembalikan konfigurasi, bukan revisi lama. Pin lama tetap usang: pilih run baru dan pin revisi terbaru untuk operasi baru. Disable/revoke yang sudah dikomit sebelum admission menolak operasi; disable setelah admission tidak dapat membatalkan permintaan yang sudah diterima atau biaya provider. Mode offline menolak invokasi, bukan mengganti hasil dengan fixture. Tidak ada plugin yang memberi otorisasi publish atau rilis.


### Pilih Claude Code atau Grok dengan registry yang sama

Gunakan fungsi `m` / `p` dari contoh wheel di atas dan project `pilot`. Siapkan hanya kunci untuk provider yang Anda pilih di pengelola secret lokal. Jangan menempatkan kunci di argumen, file config, repo atau chat. Perintah berikut **mengirim satu file ke vendor dan dapat dikenai biaya**; periksa rencana lokal dan batas biaya akun sebelum menjalankan.

**Claude Code** ([penyiapan native](integrations/claude-code.md)): profil `propose_test` menghasilkan teks unit test Python dari satu blob Git; tidak menjalankan tes usulannya. Binary resmi, versi, hash dan flag tetap diperiksa oleh implementasi native. Buat direktori state baru, privat dan di luar checkout.

```sh
mkdir -m 700 "$PRIVATE/claude"
m claude prepare --state-dir "$PRIVATE/claude" --project pilot --run-key claude-test \
  --repo "$CHECKOUT" --head "$COMMIT" --file "$FILE" --source-sha256 "$FILE_SHA256" --binary "$CLAUDE_BINARY"
p install claude-code --ref mode_ref=policy://operator/consent
p enable claude-code --expected 1
p pin claude-code --run claude-test
p invoke claude-code --run claude-test --revision 2 --state-dir "$PRIVATE/claude" \
  --repo "$CHECKOUT" --head "$COMMIT" --file "$FILE" --source-sha256 "$FILE_SHA256" \
  --binary "$CLAUDE_BINARY" --allow-provider --share-file --accept-estimated-cost
m claude status --state-dir "$PRIVATE/claude" --project pilot --run-key claude-test \
  --head "$COMMIT" --file "$FILE" --source-sha256 "$FILE_SHA256"
```

**Grok** ([penyiapan xAI](integrations/grok-owner-review.md)): memakai API xAI Responses, bukan CLI bernama Grok. Gunakan ID model teks persis yang tersedia pada akun Anda. Hanya file yang sudah ditinjau berikut yang dibagikan:

```sh
mkdir -m 700 "$PRIVATE/grok"
m grok-review plan --repo "$CHECKOUT" --revision "$COMMIT" --source "$FILE" \
  --sha256 "$FILE_SHA256" --model "$GROK_MODEL" --project pilot --run-key grok-review
p install grok --ref mode_ref=policy://operator/consent
p enable grok --expected 1
p pin grok --run grok-review
p invoke grok --run grok-review --revision 2 --repo "$CHECKOUT" --commit "$COMMIT" \
  --source "$FILE" --sha256 "$FILE_SHA256" --model "$GROK_MODEL" --attempt 1 \
  --state-dir "$PRIVATE/grok" --allow-paid-source-upload --confirm-sha256 "$FILE_SHA256"
```

Dalam `plugins invoke grok`, `--revision` adalah revisi **plugin**, `--commit` adalah revisi **Git**. Keduanya wajib cocok. Perintah ulang dengan pin dan state yang sama membaca receipt yang tersimpan dan memeriksa digest artefak, tidak mengirim ulang ke vendor. Untuk melihat admission yang sudah terjadi, gunakan `p admission grok --run grok-review`; admission bukan keberhasilan vendor. Status `unknown` dan proposal yang perlu review manusia tidak memberi izin rilis. Orca adalah observer terpisah, bukan coding provider.

Registry mengatur jalur invocation yang memilih registry ini; bukan firewall atas CLI native, credential operator, atau percakapan yang sudah berjalan. Untuk mencabut akses vendor, gunakan kontrol akun vendor; Mandor tidak merotasi kunci atau membatalkan tagihan.

Untuk menyambungkan receipt dengan admission, periksa project/run/plugin/revisi lalu cocokkan `admission.receipt_scope_sha256` dengan `mandor.plugins.provenance.receipt_scope_sha256(plugin_id, native_receipt)`. Hash itu mengikat commit, digest input dan identitas provider/model (untuk GitHub: repo, workflow, run/attempt, dan head). Verifikasi **terpisah** status native dan digest byte artefak; admission saja tidak membuktikan eksekusi. Admission lama sebelum v3 tidak memiliki witness (`null`), tidak diberi bukti baru secara retrospektif dan tidak otomatis mengirim ulang.
