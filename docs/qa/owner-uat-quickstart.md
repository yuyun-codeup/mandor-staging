# Mulai uji Mandor dari paket UAT

Paket ini berisi **wheel yang bisa dipasang** dan **aplikasi operator ReUI** dari satu commit. Tidak perlu clone, npm atau akun cloud untuk memeriksa instalasi. Membuka ReUI untuk data Anda sendiri memerlukan laporan observasi yang sudah dibuat, **bukan** screenshot atau database contoh. CI memakai transport terkontrol; paket tidak membuktikan akses ke sandbox nyata dan tidak menerbitkan apa pun.

1. Unduh artefak `mandor-owner-uat-…` dari workflow **Sandbox owner acceptance (controlled transport)** yang hijau pada repository yang Anda percayai. Ekstrak ke direktori baru. Cocokkan isi `source-revision.txt` dengan commit penuh di halaman run. Pada macOS: `shasum -a 256 -c MANIFEST.sha256`; pada Linux: `sha256sum -c MANIFEST.sha256`. Jika gagal, jangan lanjut. Hash memeriksa integritas, bukan menggantikan kepercayaan pada sumber ZIP.
2. Siapkan Python 3.11+ dan uv pada Linux/macOS. Dari folder ekstraksi:

~~~sh
set -eu
uv venv --python 3.11 .venv
uv pip install --offline --no-index --python .venv/bin/python ./dist/mandor-*.whl
.venv/bin/mandor --version
.venv/bin/mandor owner-test doctor
~~~

3. Untuk **satu task dari tracker sampai hasil coding**, buka `UJI-PROVIDER.md` di ZIP. Semua tautannya menunjuk dokumentasi pada commit paket ini. Gunakan `M=("$PWD/.venv/bin/mandor" owner-test)` bila mengikuti contoh Bash dari ZIP. Pilih tepat satu provider dan mode eksekusi. `doctor` tidak menguji akun/biaya. GitHub Apps untuk issue/PR/draft di alur penuh juga memerlukan izin **Issues: read** dan **Pull requests: read**, di samping izin baca untuk Metadata/Contents/Actions. Berhenti pada preflight apabila belum ada target sandbox dan izin yang sesuai.

   Jika hanya ingin **membaca satu run GitHub dalam ReUI**, panduan ringkas di bawah tidak menghubungi coding provider. Untuk konfigurasi Anda, buat direktori privat baru dengan `pilot=$(mktemp -d)`, lalu `.venv/bin/mandor sandbox init --config "$pilot/config.json"`. Isi project, repo dan ID numerik, branch, SHA commit lengkap serta ID workflow sandbox yang **Anda periksa sendiri**. Jika workflow belum ada di target, jangan menebak ID: lakukan penyiapan sandbox dan pemasangan workflow yang disetujui pada langkah 4, kemudian lengkapi konfigurasi. File `examples/config.example.json` hanya template, sengaja tidak valid untuk koneksi. Jangan isi token di file, argumen CLI atau issue. Jalankan `.venv/bin/mandor sandbox doctor --config "$pilot/config.json"` untuk validasi **offline**.
4. Sesudah staging, izin, target dan jendela uji siap, pasang workflow yang telah Anda review dari `examples/mandor-sandbox-acceptance.yml` pada repo sandbox, jalankan sendiri dari Actions, lalu gunakan run ID dan attempt tersebut. Token instalasi GitHub App sementara, khusus sandbox, dengan Metadata/Contents/Actions **read**, hanya di environment lokal `MANDOR_GITHUB_TOKEN`. Tanpa izin eksplisit, berhenti di langkah 3. Contoh perintah setelah Anda siap:

~~~sh
.venv/bin/mandor sandbox observe --config "$pilot/config.json" \
  --run-id "$RUN_ID" --attempt "$ATTEMPT" --allow-network --evidence "$pilot/run.json"
.venv/bin/python -m mandor.dashboard --sandbox-config "$pilot/config.json" \
  --sandbox-observation "$pilot/run.json" --project "$PROJECT" \
  --expected-run-id "$RUN_ID" --expected-attempt "$ATTEMPT" --role auditor --assets "$PWD/desk"
~~~

Buka URL localhost yang ditampilkan oleh launcher, jangan membagikan URL sesi. Bandingkan commit, attempt dan status dengan halaman Actions yang Anda buka sendiri. Ini pengamatan satu run yang **operator mulai**, bukan peluncuran coding agent atau izin rilis. Panduan seluruh fitur pada commit paket: ganti `SHA` dengan isi `source-revision.txt` dalam `https://github.com/yuyun-codeup/mandor-staging/blob/SHA/docs/qa/sandbox-owner-acceptance.md`. Jangan unggah hasil atau konfigurasi privat ke GitHub publik.

**Apa yang termasuk:** wheel dasar Mandor, aset web ReUI, template konfigurasi dan contoh workflow, bukan database, laporan pengguna, atau kredensial. Instalasi wheel dasar dapat dilakukan offline; pengamatan GitHub nyata membutuhkan jaringan. ZIP tidak menyertakan SDK S3, aplikasi desktop Orca, CLI vendor Codex/Claude/Specify, akses model Grok, paket autentikasi atau kredit API. Beberapa fitur opsional, bila tersedia pada SHA pilihan, memerlukan dependency tambahan (misalnya extra `s3`), instalasi dari sumber resmi, dan persetujuan pengiriman data/biaya kepada penyedia. Periksa dukungan, versi dan batas setiap adapter pada SHA yang sama. Jangan menjalankan semua penyedia sekaligus. Tidak ada keharusan mengaktifkan provider berbayar untuk mencoba pemasangan wheel atau memeriksa konfigurasi offline.
