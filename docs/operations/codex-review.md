# Review kode asli dengan Codex CLI (opt-in pemilik)

Ini adapter **review satu berkas**, bukan demo fixture atau agen yang otomatis
mengedit repo. Codex CLI resmi **0.180.0** membaca satu prompt review di
container sementara. Hanya satu permintaan teks ke OpenAI diizinkan.
Hasilnya adalah saran perubahan dan tes untuk ditinjau manusia. Mandor tidak
menjalankan, menerapkan, commit, atau menerbitkan respons model.

## Siapkan runtime secara lokal

CI kompatibilitas memakai Linux amd64 dan **binary resmi**: tidak ada API key
atau panggilan model. Untuk uji berbayar gunakan komputer yang Anda kuasai,
Python 3.11+, Git di `/usr/bin/git`, uv, dan Docker lokal yang mendukung
`--network=none`, filesystem read-only dan batas cgroup. Docker Desktop Mac
dengan mesin Linux bisa menggunakan jalur yang sama: unduh arsip **Linux**,
bukan binary Darwin; Apple Silicon memakai arm64 dan Intel memakai amd64.
Native macOS/arm64 tidak diklaim telah diuji CI. Alternatifnya gunakan VM
Linux amd64 terisolasi. Docker daemon jarak jauh tidak didukung.

- Siapkan image dengan `docker pull python@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254`.
- Unduh dari [rilis resmi Codex 0.180.0](https://github.com/openai/codex/releases/tag/rust-v0.180.0):
  `codex-x86_64-unknown-linux-musl.tar.gz` atau
  `codex-aarch64-unknown-linux-musl.tar.gz` sesuai arsitektur. Jangan ekstrak.
  Perintah memverifikasi ukuran dan SHA-256 arsip terhadap pin sebelum
  memasang binary read-only ke container; tidak mencari executable dari repo/PATH.
- Tunjuk checkout Git biasa (bukan linked worktree atau shallow partial clone
  yang belum memuat blob). Siapkan **satu** berkas kode nonrahasia maksimum
  16 KiB dan review versi *committed*, bukan salinan working tree. Pilih model
  yang mendukung Responses dan tersedia di akun Anda.

## Uji dari checkout Mandor yang dipin

Contoh awal memakai berkas publik bawaan. Untuk review kode sendiri, ganti
`CHECKOUT`, `FILE`, `PROJECT` dan `MODEL`. Jangan pilih data sensitif;
pemeriksaan pola token bukan detektor rahasia yang sempurna.

```bash
CHECKOUT="$(pwd -P)"
FILE=examples/codex/sample.py
COMMIT="$(git -C "$CHECKOUT" rev-parse HEAD)"
git -C "$CHECKOUT" show "$COMMIT:$FILE"
SHA="$(git -C "$CHECKOUT" show "$COMMIT:$FILE" | shasum -a 256 | cut -d' ' -f1)"
PROJECT=acceptance
KEY=review-01
MODEL=gpt-5.4
# Bash array; zsh juga mendukung sintaks ini.
ARGS=(--checkout "$CHECKOUT" --commit "$COMMIT" --file "$FILE" --sha256 "$SHA"
      --project "$PROJECT" --run-key "$KEY" --model "$MODEL")
uv run --locked mandor codex plan "${ARGS[@]}"
```

`plan` tidak menjalankan Codex, tidak meminta API key dan tidak menghubungi
jaringan. Periksa path, digest, jumlah byte, model dan destination. File dibaca
dari blob Git yang terikat SHA commit dan SHA-256 isi. Symlink, submodule,
binary, path traversal, dan konten berisiko ditolak. **Pemilik** baru menjalankan
perintah berikut setelah menyetujui pengiriman source dan tagihan.

Sediakan API key proyek OpenAI **lokal** melalui variabel
`MANDOR_CODEX_API_KEY` dari secret manager. Jangan tempelkan key di chat,
repo, perintah, output, atau issue. Gunakan proyek uji khusus, model yang
diizinkan, dan kontrol pemakaian yang sesuai. Batas satu permintaan, 1500 token
output dan timeout bukan batas biaya finansial terjamin; timeout tidak
membatalkan biaya permintaan yang mungkin sudah diterima provider.

```bash
# ARCHIVE menunjuk ke arsip rilis yang sudah diunduh.
uv run --locked mandor codex run "${ARGS[@]}" --state-dir ./private-codex-state \
  --archive "$ARCHIVE" --share-file --allow-provider --accept-cost
uv run --locked mandor codex receipt --state-dir ./private-codex-state \
  --project "$PROJECT" --run-key "$KEY" --output ./private-review.txt
```

Di luar checkout Mandor, ganti `uv run --locked mandor` dengan
`uvx --offline --from /absolute/path/to/mandor-version-py3-none-any.whl mandor`
dan gunakan nama wheel sebenarnya. Konfigurasi source tetap menunjuk ke checkout
yang Anda pilih. Review disimpan lokal dengan mode 0600; output harus file baru.
Isinya tidak tepercaya: baca sebagai teks, jangan langsung eksekusi saran.
Pisahkan orang yang meninjau hasil dan pemilik keputusan rilis.

## Batas data, jaringan, dan bukti

Container tidak punya jaringan keluar, mount repo, home pemilik, socket Docker,
atau credential. Yang dipasang read-only hanya binary resmi dan skrip bridge
Mandor; direktori kerja dan profil kosong, tanpa hook/MCP pengguna. Codex
memakai `exec --ephemeral --sandbox read-only` dengan approval `never`.
CLI membuat konteks review aslinya. Bridge memeriksa model dan prompt, lalu
host memverifikasi digest atas input/instruksi asli dan meneruskan teks tersebut
tanpa mengganti prompt. Selain source yang disetujui, provider melihat instruksi
native Codex dan konteks container sementara. Host hanya mengirim satu POST
TLS ke `https://api.openai.com/v1/responses`. Tools dinonaktifkan pada request,
`store=false`, tidak ada redirect, retry, pemanggilan alat, atau sambungan balik.
Respons tool-call ditolak. Field `model` pada receipt adalah **model yang diminta**.
Sebelum menerima hasil, Mandor mengikat model yang dilaporkan provider pada nama
itu atau variannya dengan suffix versi tanggal YYYY-MM-DD, bukan keluarga lain. Jangan ubah profil jadi writable untuk mengatasi error.

Sebelum eksekusi, satu klaim SQLite dicatat atomik menurut project/run-key.
Replay mengembalikan receipt lama, tidak mengulang panggilan. Kesalahan sebelum
permintaan meninggalkan `rejected`; jika request mungkin telah terkirim,
`unknown` mengharuskan rekonsiliasi oleh pemilik. Ctrl-C menghentikan container,
bukan membatalkan tagihan server secara terjamin. Key baru berarti upaya berbayar
baru. Keberhasilan berstatus `review_pending`, menyimpan digest artefak dan
selalu menahan publish/rilis. Simpan bukti internal; jangan unggah review atau
data provider ke issue publik.

Output provider yang memantulkan kunci sesi atau pola kredensial umum ditolak sebelum diteruskan ke CLI terisolasi atau disimpan sebagai artefak. Jika prompt sudah terkirim, status tetap `unknown`, tanpa pengiriman ulang otomatis atau review yang bisa diekspor. Pemeriksaan pola ini bukan jaminan mendeteksi semua informasi rahasia; pilih hanya bahan yang aman dibagikan.
