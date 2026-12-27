# Proposal draft PR sandbox: operator yang membuat dan memeriksa

Mandor **tidak** membuat PR, push branch, merge, publish, atau melakukan deployment.
Perintah ini memverifikasi satu perubahan yang sudah ada di GitHub, lalu memberi
tautan perbandingan untuk operator. Hanya metode GET yang digunakan. Perintah
verifikasi sesudahnya dapat melihat draft yang cocok, bukan membuktikan siapa yang membuatnya.

## Sebelum memulai

- Pilih repo GitHub.com sandbox milik operator dan token installation read-only
  untuk satu repo (Contents, Metadata, Actions, Pull requests). Gunakan alur
  [GitHub sandbox](github-sandbox-read.md); jangan berikan token ke worker.
- Operator meninjau **bytes file** secara independen, termasuk konten sensitif.
  Catat SHA-256 dari bytes yang ditinjau. Salin file tersebut ke lokasi privat
  di mesin operator (file biasa UTF-8, bukan symlink/hardlink, bukan executable).
- Pada repo sandbox, operator menyiapkan branch kandidat sendiri. Tepat **satu
  commit langsung di atas SHA base**, satu file biasa mode 100644 ditambah/diubah,
  tidak ada rename/delete, merge commit, perubahan lain, atau repo fork.
  Contoh: `docs/mandor-pilot.md`. Mandor tidak menerapkan output model secara otomatis.
  Didukung juga README.md atau file terpilih di `src/`, `tests/`, `docs/`
  (.py, .md, .txt, .ts, .tsx, .js, .jsx, .rs, .go). Maksimum 256 KiB; workflow,
  path tersembunyi, nama credential dan tipe executable/symlink tidak didukung.
  Anggap semua konten model/artefak sebagai input belum dipercaya.
- Jalankan workflow sandbox acceptance untuk SHA branch kandidat dan buat
  observasi sukses dengan `mandor sandbox observe`. Nomor run, attempt dan
  konfigurasi harus sama; verifikasi run diulang sebelum proposal/receipt.
  Sasaran repo kecil: tree rekursif lengkap <=4096 entri dan respons API <=1 MiB.

## Persiapkan proposal

Ganti angka dan pin contoh di bawah dengan nilai yang sudah diverifikasi. SHA base
adalah revisi tujuan yang ditinjau operator, bukan nama branch. Gunakan direktori
privat; `--proposal` menulis file 0600 baru dan tidak mengganti file lama.

```sh
uv run --locked mandor sandbox draft-prepare --config pilot.json --observation run.json \
  --run-id 8100 --attempt 1 --artifact ./reviewed-file.txt --base-branch main \
  --base-sha "$REVIEWED_BASE_SHA" --path docs/mandor-pilot.md \
  --reviewed-sha256 "$INDEPENDENT_ARTIFACT_SHA256" --proposal proposal.json \
  --confirm-reviewed --allow-network
```

`prepared_only` berarti local artifact, GitHub blob, dua referensi, diff, repo dan
run sesuai pada saat pembacaan; **belum ada draft baru**. Simpan `proposal_sha256`
di catatan privat. Tautan `compare_url` menggunakan **branch yang dapat bergerak**.
Di GitHub, periksa kembali repo, base/head, satu file dan digest, lalu secara manual
pilih **Create draft pull request**, bukan merge atau tombol publish lain. Jangan
lanjut bila ada drift; ulangi review dan buat proposal baru atas pin yang benar.

## Verifikasi draft setelah tindakan manusia

```sh
uv run --locked mandor sandbox draft-verify --config pilot.json --observation run.json \
  --run-id 8100 --attempt 1 --artifact ./reviewed-file.txt --proposal proposal.json \
  --proposal-sha256 "$PROPOSAL_SHA256" --pr 7 --allow-network
```

`matching_draft_observed` berarti **satu PR yang dipilih** saat itu masih open,
draft, tidak merged, repo/base/head/branch/SHA dan isi file cocok. Ini bukan
validasi semua kebijakan approval, tanda tangan, atau bukti deployment. Perubahan
base, branch, file, run atau status PR membuat pembacaan gagal; tidak ada auto-retry,
force-push atau fallback fixture. Untuk persetujuan review GitHub setelah operator
mengubah draft menjadi ready, jalankan [pembaca review](github-sandbox-review.md).
