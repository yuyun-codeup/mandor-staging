# Satu tugas Mandor dengan coding provider nyata (sandbox)

`mandor owner-task` adalah jalur **alternatif** dari perintah langsung
`mandor codex run`: pilih satu saja, jangan menagih dua kali untuk task sama.
Ini bukan daemon, auto-merge, atau job produksi. Mulai dengan Codex dan plugin
`codex-cli`. Profil lain hanya tersedia bila builtin terkait sudah ada,
diaktifkan dan dipin; tidak ada pengganti fake atau fallback ke model lain.

## Buat scope dan jalankan secara terpisah

Contoh Bash di klon Mandor yang sudah dipin. `uv run --locked mandor` dapat
diganti `uvx --offline --from /abs/mandor-0.1.0-py3-none-any.whl mandor`.
`uvx --offline` hanya mengatur pengambilan paket; **bukan** pemblokir jaringan
untuk eksekusi provider. Gunakan sandbox POSIX, checkout Git mandiri terpisah
berisi satu file yang boleh dikirim, kredensial sandbox khusus dan batas akun.
Jangan masukkan credential dalam argumen, log, GitHub, chat, atau file repo.

```bash
umask 077
PRIVATE=$(mktemp -d)
STATE="$PRIVATE/task-state"; mkdir -m 700 "$STATE"
PROJECT=sandbox; RUN=review-one
PLUGIN=codex-cli; REGISTRY="$PRIVATE/plugins.sqlite"
M=(uv run --locked mandor)
"${M[@]}" plugins --db "$REGISTRY" --project "$PROJECT" install "$PLUGIN" --ref mode_ref=policy://operator/consent
"${M[@]}" plugins --db "$REGISTRY" --project "$PROJECT" enable "$PLUGIN" --expected 1
"${M[@]}" plugins --db "$REGISTRY" --project "$PROJECT" pin "$PLUGIN" --run "$RUN"
```

Pada store baru versi aktif umumnya 2; periksa hasil `plugins inspect`
dan gunakan **revisi aktual**. Buat referensi kredensial satu kali: ekspor
`MANDOR_CODEX_API_KEY` melalui secret manager lokal (bukan mengetik key ke history).
Perintah berikut memverifikasi kunci lokal, tidak memanggil API:

```bash
ACCOUNT="$PRIVATE/account.json"
"${M[@]}" owner-task bind-credential --project "$PROJECT" --provider codex --account-file "$ACCOUNT"
REPO=/absolute/path/to/reviewed-sandbox-clone
FILE=src/example.py
REV=$(git -C "$REPO" rev-parse HEAD)
SHA=$(git -C "$REPO" show "$REV:$FILE" | shasum -a 256 | cut -d ' ' -f 1)
MODEL=gpt-REPLACE-WITH-APPROVED-MODEL
PIN=(--state-dir "$STATE" --registry "$REGISTRY" --project "$PROJECT" --run "$RUN"
     --provider codex --plugin-revision 2 --account-file "$ACCOUNT"
     --checkout "$REPO" --commit "$REV" --file "$FILE" --sha256 "$SHA" --model "$MODEL")
"${M[@]}" owner-task enqueue "${PIN[@]}"
"${M[@]}" owner-task status --state-dir "$STATE" --project "$PROJECT" --run "$RUN"
```

`account.json` (0600) mengikat satu kunci dengan tantangan acak per
project/provider; tidak berisi kunci mentah atau fingerprint global. Jangan
bagikan file tersebut. Ini pin kredensial lokal, **bukan** verifikasi identitas
akun/billing pada provider. Enqueue tidak membaca environment credential,
tidak meminta model, dan mengatomikkan task, run, step, lease, attempt, job,
audit serta outbox di database SQLite khusus. Job berjenis `owner_review`
tidak dapat diambil antrean fake.

**Hanya setelah** manusia meninjau blob Git, model, akun dan biaya, siapkan
arsip Codex resmi sesuai panduan `mandor codex plan`. Perintah berikut
dapat mengirim kode dan menimbulkan biaya:

```bash
"${M[@]}" owner-task execute "${PIN[@]}" --archive /absolute/path/to/pinned-codex.tar.gz \
  --allow-provider --share-file --accept-cost
"${M[@]}" owner-task status --state-dir "$STATE" --project "$PROJECT" --run "$RUN"
```

Lease/fence, pin plugin hidup dan reservasi SQLite mendahului pemanggilan.
Hasil sukses coding adalah **task review, step/attempt succeeded, run running,
gate waiting** dengan digest hasil asli di local CAS; bukan tanda lulus rilis.
Laporan tidak mengekspor source, credential atau teks model. Hanya operator
lokal yang boleh membaca hasil sebagai teks. Snapshot owner dan audit dapat
diperiksa tanpa panggilan tambahan; jalur impor #223 memakai
`read_status(state_dir, project, run)` dan
`export_review(state_dir, project, run)` dengan digest byte terverifikasi.

Bila menerima `UNKNOWN`/exit 3, timeout, restart atau lease kedaluwarsa,
**jangan hapus task atau mengganti run key untuk retry otomatis**. Periksa
status dan pembayaran secara independen. Jika provider adapter ternyata sempat
menyimpan receipt + hasil privat yang cocok sebelum crash, lakukan observasi
lokal saja (tanpa key API, biaya, atau pemanggilan baru):

```bash
"${M[@]}" owner-task reconcile "${PIN[@]}"
```

Tanpa hasil asli terikat, task tetap tertahan; operator tidak boleh membuat
receipt buatan atau menyimpulkan provider gagal. Simpan seluruh direktori
`$PRIVATE` privat untuk review. Bersihkan hanya sandbox disposable, setelah
reconciliation/handoff; menghapusnya menghilangkan proteksi deduplikasi.
Tidak ada kirim notifikasi, otorisasi publish, tulis repo, atau release
otomatis. Bukti CI memakai provider/transport terkendali, bukan panggilan hidup.


## Buka run yang tadi di dashboard ReUI

Setelah enqueue atau eksekusi, ekspor **snapshot baru** ke direktori privat
0700 di luar state. Isinya hanya baris graph kanonis yang benar-benar ada
untuk *satu* project/run; tidak ada body model, credential binding, tabel
privat, atau data run tetangga. Snapshot ini tidak mengikuti perubahan
selanjutnya. Jangan mengubah permission atau membuka database aktif di desk.

```bash
DESK=$(mktemp -d)
"${M[@]}" owner-task seal-desk --state-dir "$STATE" --project "$PROJECT" --run "$RUN" \
  --output "$DESK/run.sqlite"
uv run --locked python -m mandor.dashboard --database "$DESK/run.sqlite" \
  --project "$PROJECT" --role auditor --assets /absolute/path/to/extracted-matching-ui-assets
```

Gunakan bundle HTML/CSS/JS ReUI dari revisi Mandor yang cocok, bukan arsip
screenshot. Dashboard berjalan lokal dan menampilkan identitas record dengan
alias; verifikasi state task, run, attempt dan gate pada snapshot tersebut.
`provider: disabled` di desk berarti tampilan ini tidak memiliki akses
provider, bukan hasil observasi status penagihan atau klaim bahwa model hidup.


### Pilihan lain

- [Claude Code](claude-code.md): plugin `claude-code`, provider `claude`,
  model `haiku`, kunci sandbox `ANTHROPIC_API_KEY`, `execute --binary /abs/native/claude`
  sebagai pengganti `--archive`. Hasil adalah proposal unit test, **tidak dieksekusi**.
- [Grok/xAI](grok-owner-review.md): plugin `grok` (bukan nama CLI `grok-review`),
  provider `grok`, model teks xAI yang disetujui, `MANDOR_XAI_API_KEY`,
  tanpa `--binary` atau `--archive`. Hasil adalah review dari Responses API.
- [Codex](../operations/codex-review.md): plugin `codex-cli`, provider `codex`,
  satu arsip CLI native yang sesuai, kunci akun sandbox OpenAI. Wajib siapkan
  image Docker terpin sesuai panduan; tidak ada fallback ke eksekusi bebas di host.

Buat run dan binding terpisah per pilihan. Ketiga flags izin tetap wajib
setiap operasi `execute`; tidak ada persetujuan yang tersimpan untuk tugas berikutnya.

Setiap attempt memakai direktori native 0700 baru dengan nama acak yang baru dicatat saat klaim. Admission plugin terdahulu untuk run key itu ditolak sebelum pengiriman; hasil dari eksekusi langsung sebelumnya tidak dihitung sebagai eksekusi kanonis baru. Reconcile membaca slot native yang sama tanpa menjalankan adapter lagi.

Fencing diperiksa kembali tepat sebelum mediator Codex mengirim request, sebelum Grok memanggil endpoint, atau sebelum Claude memulai proses CLI berbayar. Jika lease atau revisi plugin habis selama preflight, Mandor menahan pengiriman itu. Setelah request atau proses resmi sudah diserahkan, biaya dan hasil akhir tidak dapat dibatalkan oleh SQLite; gunakan status/reconcile tanpa retry otomatis.

Untuk satu hasil canonical yang sudah tertahan di gate review, ikuti [backup/restore operator terikat](owner-backup.md). Arsip lokal bukan izin menjalankan provider atau bukti rilis.
