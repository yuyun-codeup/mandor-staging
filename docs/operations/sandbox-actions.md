# Mengamati satu workflow sandbox GitHub Actions

Backend ini **membaca satu run nyata** pada GitHub.com. Mandor tidak membuat run,
tidak mengikuti daftar run terbaru, tidak mengunduh log atau artifact, dan tidak
menjalankan ulang workflow. Workflow yang sukses membuktikan hanya pekerjaan
runner yang dipilih. Itu bukan bukti semua fitur, staging, atau otorisasi rilis.

## Persiapan operator

1. Pilih repo **sandbox** yang terisolasi dan telah diotorisasi. Jangan uji di
   repo produksi. Periksa dan salin hanya
   [.github/workflows/mandor-sandbox-acceptance.yml](../../.github/workflows/mandor-sandbox-acceptance.yml)
   ke path yang persis sama pada default branch sandbox. Ini workflow manual
   dengan satu job pada runner GitHub-hosted, tanpa checkout, third-party action,
   secrets, atau akses tulis. Jangan gunakan workflow pengganti yang tidak
   direview. Pastikan workflow di **commit pilot** juga merupakan file yang direview.
2. Catat ID repo numerik, workflow ID numerik, nama branch, dan SHA lengkap
   commit hasil review. Verifikasi scope GitHub App/token yang hanya bisa
   membaca repository sandbox: Metadata, Contents, dan Actions (read).
   Operator yang melakukan dispatch menggunakan sesi GitHub sendiri dengan izin
   terpisah, bukan token Mandor. Jangan tempelkan token pada CLI atau log.
3. Pilih workflow **Mandor sandbox acceptance** di tab Actions pada repo itu,
   pilih **Run workflow** dan branch hasil review. Simpan ID run dari URL dan
   nomor attempt dari halaman run. Jika ref bergerak sebelum dispatch atau
   workflow lain yang dijalankan, Mandor harus menolak hasil, bukan mengubah
   target agar sesuai. Nomor attempt normal pertama adalah 1.
4. Untuk mencocokkan metadata melalui GitHub CLI milik operator, gunakan
   `gh api repos/OWNER/REPO --jq .id` dan
   `gh api repos/OWNER/REPO/actions/workflows/mandor-sandbox-acceptance.yml --jq .id`.
   Tidak dibutuhkan endpoint untuk menulis. Gunakan `mandor sandbox --help`
   dari versi yang telah memuat CLI sandbox (#202) untuk menentukan target
   dan menjalankan observasi. Jangan menggunakan `mandor provider-pilot` untuk
   ini: perintah lama itu sengaja menjalankan fixture.

## Apa yang diperiksa

Observasi satu kali memeriksa repository, repository asal head, full SHA,
branch, run ID, path dan ID workflow, event manual dan attempt. Jika run sukses,
Mandor membaca daftar job untuk **attempt tersebut**. Harus ada tepat satu job
yang cocok dengan run, SHA, nama, dan satu langkah pemeriksaan yang sukses.
Pembacaan run terakhir menolak jika attempt berubah. Output hanya ID, SHA dan
status/kode alasan tetap; tidak menyimpan payload mentah. `pending`/`running`
berarti periksa ulang **run dan attempt yang sama**. Jika koneksi gagal atau
`unknown`, jangan mengulang dispatch otomatis. Jika operator memang memilih
re-run, review kembali dan pilih attempt baru secara eksplisit. Untuk
`succeeded` sekalipun, `publish_authorized` tetap false.

Kontrak baca yang digunakan mengikuti dokumentasi GitHub untuk [workflow
runs](https://docs.github.com/en/rest/actions/workflow-runs#get-a-workflow-run)
dan [jobs per attempt](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt).
Tes CI Mandor memakai respons terkontrol untuk endpoint yang sama; bukti live
hanya berasal dari operator yang benar-benar menjalankan pilot di sandbox.
