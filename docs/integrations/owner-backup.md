# Rehearsal backup dan restore satu hasil owner-task asli

Ini bukan demo yang membuat task sintetis. Anda memilih **satu operasi yang sudah Anda jalankan** melalui [owner-task](canonical-owner-task.md), mengekspor graph SQLite dan byte artefak lokal aslinya, lalu membuka salinan disposable. Tidak ada akses provider, biaya model, dispatch, upload atau persetujuan rilis dari ketiga langkah ini. Jangan gunakan database produksi.

**Sebelum mulai:** simpan run key asli dan receipt dari `owner-task status`. Pilih dedicated `state-dir` privat yang hanya berisi **satu proyek, satu run, satu attempt** dengan hasil `attempt_state=succeeded`, task `review` dan gate `waiting`. Jika berisi data proyek/operasi lain, perintah menolak; jangan menghapus proyek tetangga agar lolos. Pending, UNKNOWN, data ambigu atau tanpa artefak bukan hasil lengkap. Tutup writer pada workspace sandbox. Ambil `commit_sha` dan `artifact_sha256` dari status yang sudah Anda cocokkan dengan worktree dan artefak yang ingin dipulihkan.

Contoh Bash (pakai lokasi absolut privat di luar checkout). Tidak perlu token/provider/secret di shell ini:

```bash
umask 077
mkdir -m 700 "$HOME/mandor-rehearsal-1"  # lokasi baru
B="$HOME/mandor-rehearsal-1"
S="$HOME/mandor-private/state"           # root owner-task Anda
PIN=(--project "$PROJECT" --run "$RUN_KEY" --commit "$COMMIT_SHA" --artifact-sha256 "$ARTIFACT_SHA256")

uv run --locked mandor owner-backup snapshot --state-dir "$S" "${PIN[@]}" --output "$B/archive"
# Salin manifest_sha256 dari JSON stdout dan simpan terpisah, bukan membacanya ulang dari arsip.
uv run --locked mandor owner-backup restore --archive "$B/archive" "${PIN[@]}" \
  --manifest-sha256 "$MANIFEST_SHA256" --output "$B/reopened"

# Verifikasi lagi nanti, setelah proses snapshot dan restore berakhir:
uv run --locked mandor owner-backup verify --archive "$B/archive" --restored "$B/reopened" \
  --manifest-sha256 "$MANIFEST_SHA256" "${PIN[@]}"
uv run --locked mandor owner-task status --project "$PROJECT" --run "$RUN_KEY" --state-dir "$B/reopened"
```

Untuk wheel yang tepat: ganti `uv run --locked mandor` dengan `uvx --from /lokasi/mandor-0.1.0-py3-none-any.whl mandor` (substitusikan nama berkas wheel yang Anda verifikasi). Kedua direktori output **harus baru**, di bawah parent `0700` milik Anda dan tidak di dalam source. Jangan buka archive publik atau commit isinya: arsip memuat **byte keluaran model privat**. Output CLI hanya pin/digest, hitungan audit/outbox dan status, bukan konten.

**Yang diperiksa:** app ID/store canonical, schema yang tepat, tidak ada project/run lain atau tabel tak dikenal, ikatan task→run→step→attempt/job/lease/gate, SHA asal dan checksum artefak di SQLite/CAS, identitas produsen, receipt native bersih, audit dan outbox. Mandor menulis ulang hanya baris canonical terpilih ke DB baru (bukan menyalin halaman terhapus), menggunakan helper backup/restore SQLite, menulis artefak ke CAS privat, membuka ulang graph serta membaca kembali byte sebenarnya. Status di terminal kedua harus sama dengan sumber. `verify` membandingkan graph dan byte arsip terpin dengan store yang dibuka ulang serta receipt lokal yang terikat ke inode direktori dan database tujuan. State asli, folder hasil `cp`, atau receipt yang ditempel sendiri bukan bukti rehearsal. Identitas inode lokal bukan tanda tangan, remote attestasi atau otoritas rilis. Pakai wheel/revisi yang sama saat restore dan verifikasi. Output `fresh_reopen_verified: true` menandai tahap ini, **bukan** izin menjalankan ulang task.

**Yang tidak dipulihkan:** repo Git/branch/PR, objek S3/GitHub, registry plugin, kredensial/file account atau material token, native provider ledger, Maildir, data proyek lain, konfigurasi infra, atau quota live. Hash pengikat historis di selection bukan kredensial. Ini salinan **inspeksi** dari satu hasil sandbox tertahan untuk review, bukan lingkungan failover yang bisa didispatch atau bukti seluruh layanan pulih. `HOLD` tetap berlaku; tidak menggantikan pengukuran staging, rotasi key, persetujuan manusia atau rilis #12/#53/#36.

Jika ada penolakan, cek pin independen (termasuk manifest yang disimpan saat snapshot), state/role/workflow, lokasi dan permission, integritas source, serta apakah ada lebih dari satu run atau writer aktif. **Jangan** hapus state asli, timpa salinan, jalankan model lagi, atau melonggarkan izin. Simpan kedua lokasi dan pilih destination baru setelah penyebab jelas. Jika proses terhenti, direktori kosong/parsial bukan arsip valid. Setelah rehearsal selesai, simpan receipt/hashes aman sesuai retensi dan bersihkan hanya salinan disposable milik Anda.

CI menguji CLI di operation canonical dengan transport provider terkontrol serta backup/restore filesystem/SQLite sebenarnya, tanpa provider, data pengguna, ataupun bukti staging hidup.
