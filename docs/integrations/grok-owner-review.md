# Review kode dengan Grok (xAI Responses)

Perintah ini **benar-benar mengirim satu file** saat pemilik memilih `run`; `plan` hanya lokal. Mandor meminta review teks singkat atas kode yang Anda pilih. Bukan Grok Build CLI, bukan sesi coding interaktif, tidak mengubah checkout, tidak menjalankan proposal, dan tidak membuka PR. Gunakan hanya repo sandbox tepercaya, hak berbagi yang jelas, dan API key khusus dengan batas akun yang Anda atur sendiri. Jangan kirim credential lewat chat atau issue.

**Kenapa API?** [Grok Build](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-shell/README.md) mempunyai mode headless dan tools, juga config/session tersendiri. Untuk batas satu file, Mandor memakai [xAI Responses API](https://docs.x.ai/developers/rest-api-reference/inference/responses) langsung tanpa sesi, tools, atau penemuan file. Jalur ini tidak mengklaim telah menguji Grok Build.

## Satu permintaan berbayar, dengan persetujuan eksplisit

Mulai dari checkout Mandor yang tepercaya. `REPO` adalah **clone Git normal** milik Anda untuk source yang direview, dengan `.git` direktori, bukan worktree tertaut. Pakai commit HEAD penuh, path relatif file kode regular, dan SHA-256 yang Anda verifikasi dari byte blob yang Anda setujui. Perubahan working tree tidak ikut dikirim. File harus UTF-8, maksimal 16 KiB; penerimaan pola lokal **bukan** jaminan bebas rahasia. Baca sendiri sebelum memilih `run`.

~~~bash
# Contoh untuk shell Bash; sumber dan private state berada di tempat berbeda.
REV=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" show "$REV:$FILE"      # baca privat sebelum menyetujui
SHA=$(git -C "$REPO" show "$REV:$FILE" | sha256sum | cut -d' ' -f1)
# MODEL harus nama model teks Grok yang tersedia pada akun dan mengembalikan ID persis itu.
# Untuk model alias yang dinormalisasi provider, pilih ID versi eksplisit pada akun.
ARGS=(--repo "$REPO" --revision "$REV" --source "$FILE" --sha256 "$SHA"
      --model "$MODEL" --project "$PROJECT" --run-key "$RUN_KEY" --attempt 1)
uv run --locked mandor grok-review plan "${ARGS[@]}"
~~~

`plan` memverifikasi SHA, memilih satu blob, dan menampilkan jumlah byte, satu permintaan dan batas output 1.800 token. Itu bukan estimasi dollar, validasi model akun, atau persetujuan biaya. Anjuran: terapkan budget melalui akun Anda sebelum menguji. Model dipilih sendiri, tidak ada fallback ke model/vendor lain.

Setelah siap, buat satu direktori privat **di luar checkout**, terpisah dari shared mount/CI. Pilih direktori yang sama untuk semua percobaan Anda agar proteksi duplikat berlaku di situ. Hindari symlink. Injeksi key khusus dari secret manager lokal Anda ke `MANDOR_XAI_API_KEY` hanya untuk proses ini. Mandor tidak perlu membaca profil, config atau credential file Anda.

~~~bash
# Sekali: buat direktori baru milik Anda dengan mode 0700 (path absolut).
mkdir -m 700 "$PRIVATE_STATE"
uv run --locked mandor grok-review run "${ARGS[@]}" --state-dir "$PRIVATE_STATE" \
  --allow-paid-source-upload --confirm-sha256 "$SHA"
~~~

Pada `run`, source terpilih, instruksi review tetap dan nama model dikirim lewat TLS langsung ke `api.x.ai/v1/responses`. Tidak ada repo/path/source lain, history, external tools, redirect, retry HTTP atau shell tool. `store:false` meminta agar response tidak disimpan untuk retrieval API; itu **bukan** janji tentang semua retensi provider. Di proses CLI POSIX khusus, seluruh koneksi DNS/TLS/baca dibatasi 65 detik; keluaran yang mencerminkan API key atau pola secret ditolak sebelum penulisan. Jika respons tidak lengkap, mengandung tool, atau model berbeda, Mandor tidak menerima hasilnya. Batas akun dan kebijakan provider tetap berlaku, bahkan jika Mandor tidak menerima hasil.

Jika sukses, baca `$PRIVATE_STATE/<private_run_directory>/review.txt` secara lokal. Isi review adalah **teks tidak tepercaya untuk diperiksa manusia**, bukan instruksi untuk dijalankan. `receipt.json` merekam provider, adapter, model, project, run key, attempt, SHA commit/input/output dan state `review_pending`. Tidak ada tanda tangan eksternal atau kewenangan publish/release. Cocokkan digest artefak sebelum meneruskannya ke CAS, PR, atau operator lain; jangan salin review atau source ke issue publik. Untuk memasang dari wheel, perintah `mandor grok-review` sama dan tidak butuh SDK tambahan.

Jika timeout/koneksi putus, output ditolak, atau listrik mati setelah reservasi: **jangan ulangi otomatis**. State `unknown`, receipt hilang dengan `request.json`, atau direktori reservasi yang belum lengkap berarti hasil/billing belum diketahui. Periksa akun/billing dan bukti privat; run key yang sama pada direktori state yang sama tidak mengirim POST kedua. Jangan mengganti kunci atau menghapus state untuk memaksa replay. Percobaan baru perlu keputusan dan izin biaya baru.

**Bukti CI:** checkout, local Git fixture dan HTTP peer di loopback menjalankan CLI produksi dengan key dummy, memeriksa body dan batas panggilan, hasil privat, timeout, redirect, file/SHA/model salah, serta ketiadaan eksekusi. Itu **bukan** hasil xAI nyata atau bukti GO. Hanya uji pemilik dengan kredensial/target sah yang memvalidasi provider.
