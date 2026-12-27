# Uji kode satu file dengan Claude Code

Ini adaptor **Claude Code print mode** untuk akun API Anthropic milik operator. Berbeda dari orkestrasi GitHub Actions dan dari contoh palsu CI: `run` memulai satu eksekusi CLI berbayar setelah operator memberi izin. Satu turn aplikasi bukan jaminan hanya satu request HTTP ke provider. Ia meminta **usulan unit test** untuk satu file Python yang dipilih; tidak menjalankan, menerapkan, meng-commit, atau mem-publish kode yang dihasilkan model.

## Sebelum memanggil provider

1. Siapkan sandbox pribadi baru dan clone Git lokal yang berisi file uji nonrahasia. Jangan pakai checkout produksi atau lingkungan terkelola dengan hook/proxy/routing yang belum diaudit. Batasi egress eksternal pada jaringan sandbox ke layanan Anthropic yang disetujui. Mandor tidak mengendalikan kebijakan jaringan atau billing akun.
2. Pasang **native Claude Code 2.1.358** resmi, bukan wrapper/alias atau paket npm. Gunakan path absolut file versi asli (bukan symlink). Saat ini Linux glibc x64/arm64 dan macOS x64/arm64 didukung. Sebelum dipakai, periksa [manifest dan tanda tangan resmi](https://code.claude.com/docs/en/setup#binary-integrity-and-code-signing). Pin berasal dari [manifest versi yang didukung](https://downloads.claude.ai/claude-code-releases/2.1.358/manifest.json); fingerprint kunci rilis Anthropic adalah `31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE`. Mandor memverifikasi panjang serta SHA-256 dari salinan privat sebelum menjalankan binary; tidak mengunduh/memasangnya.
3. Verifikasi CLI tanpa token atau panggilan model:

~~~sh
BIN="$HOME/.local/share/claude/versions/2.1.358"
uv run --locked mandor claude doctor --binary "$BIN"
~~~

4. Siapkan scope. `HEAD` dan digest harus merujuk byte di commit Git, bukan perubahan worktree. Ganti `FILE` dan `REPO` dengan contoh yang **sudah kamu tinjau dan boleh kamu kirim**. Gunakan direktori state privat dengan parent tepercaya (jangan commit/upload). Perintah berikut memakai Bash:

~~~sh
REPO=/absolute/path/to/your/sandbox
FILE=src/example.py
REV=$(git -C "$REPO" rev-parse HEAD)
DIGEST=$(git -C "$REPO" show "$REV:$FILE" | shasum -a 256 | cut -d ' ' -f 1)
STATE=$(mktemp -d)
pins=(--state-dir "$STATE" --project sandbox --run-key review-one --head "$REV" --file "$FILE" --source-sha256 "$DIGEST")
uv run --locked mandor claude prepare --binary "$BIN" --repo "$REPO" "${pins[@]}"
~~~

`prepare` memastikan pin binary dan file Git, tetapi tidak melakukan login, memeriksa saldo, atau menghubungi model. Batas: satu file .py UTF-8 maksimal 16 KiB, prompt tetap, tanpa shell, alat baca/tulis, plugin/MCP atau pengaturan repo; HOME, cwd dan environment child baru. `--bare` **saja** tidak menonaktifkan tools; Mandor juga memakai restricted mode, daftar tools kosong, MCP kosong/ketat, tanpa Chrome atau penyimpanan sesi. [Referensi CLI](https://code.claude.com/docs/en/cli-reference) dan [panduan noninteraktif](https://code.claude.com/docs/en/headless) menjelaskan perbedaannya. Pemindaian token lokal bukan jaminan bahwa file tidak mengandung data pribadi, kode rahasia, atau instruksi yang tidak semestinya.

## Hanya setelah operator menyetujui data dan biaya

Siapkan `ANTHROPIC_API_KEY` dari pengelola secret lokal yang diizinkan. Jangan kirim ke chat/issue atau taruh di file repo. Login langganan interaktif Claude bukan pengganti API key untuk bare mode ini. Atur limit di akun/provider. Mandor meminta model alias `haiku` dengan satu turn, batas keluaran yang diminta 1.024 token, timeout 90 detik, dan ambang estimasi klien US$0,10. **Ini bukan plafon tagihan**; estimasi atau biaya nyata dapat berbeda, termasuk setelah timeout.

~~~sh
uv run --locked mandor claude run --binary "$BIN" --repo "$REPO" "${pins[@]}" \
  --allow-provider --share-file --accept-estimated-cost
uv run --locked mandor claude status "${pins[@]}"
~~~

Untuk wheel, ganti awalan `uv run --locked mandor` dengan `uvx --offline --from /absolute/path/to/mandor-0.1.0-py3-none-any.whl mandor`. Offline di sini hanya berarti uv tidak mengambil paket; **`claude run` tetap mengirim byte sumber ke Anthropic**.

Direktori `$STATE/claude-*` berisi reservasi, hasil terikat, dan (jika sukses) `proposal.txt` privat. Periksa usulan **sebagai teks** dan bandingkan dengan source yang dipin; output model tak tepercaya dan belum tentu tes yang benar. Tidak ada test, patch, Git, publish atau merge otomatis dari jawaban tersebut. Status memeriksa digest artefak kembali. Sebelum eksekusi yang bisa ditagihkan, Mandor menyimpan reservasi di disk serta menyinkronkan direktori run dan parent; kegagalan sinkronisasi tidak memanggil provider. `UNKNOWN` atau exit 3 mengunci run key: jangan hapus reservasi untuk mencoba ulang; operator perlu merekonsiliasi aktivitas dan biaya di akun sebelum memutuskan percobaan baru. Bukti hanya uji sandbox operator lokal, bukan tanda tangan provider, bukti staging atau izin rilis.

Validasi kompatibilitas lokal menggunakan native Linux x64 2.1.358 resmi: seluruh argumen `run` diterima di namespace tanpa rute jaringan, HOME/cwd kosong, input sintetis dan tanpa token. CLI mengembalikan `no_credential`, tanpa penggunaan token atau biaya. Ini membuktikan parsing kombinasi argumen, **bukan** bukti model berhasil menghasilkan usulan. CI juga menguji bahwa pola credential pada usulan dihentikan sebelum pembuatan artefak.
