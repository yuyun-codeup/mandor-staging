# Impor issue dan review ke bukti uji GitHub sandbox

Perintah ini untuk operator yang **sudah** memilih satu repo sandbox dan memperoleh
otorisasi uji provider. Semua panggilan GitHub adalah GET ke api.github.com.
Tidak ada review, komentar, merge, publish, deployment, atau persetujuan rilis
yang dibuat. Berbeda dengan demo, token salah atau layanan tidak tersedia menghasilkan
kegagalan, bukan simulasi yang terlihat lulus.

1. Ikuti [panduan pembaca GitHub](github-sandbox-read.md). Untuk fitur review,
   tambahkan izin baca **Issues** dan **Pull requests** pada token instalasi
   khusus repo sandbox, selain Metadata, Contents dan Actions read. Jangan
   kirim token ke chat; masukkan `MANDOR_GITHUB_TOKEN` di mesin operator saja.
2. Gunakan satu issue biasa dan **PR terbuka non-draft** pada branch sandbox,
   tanpa fork. Tentukan nomor issue dan PR, ID akun numerik reviewer independen
   yang dipilih sebelumnya, dan angka run/attempt. Pemilihan issue untuk PR
   berasal **dari operator**, bukan bukti bahwa GitHub mencatat "closes issue".
3. Gunakan `mandor sandbox doctor` dan `mandor sandbox observe` dahulu. File
   observasi harus terikat ke seluruh konfigurasi dan run/attempt yang sama.
   Sebelum impor, simpan konfigurasi dan hasil di direktori privat pada host
   tepercaya, bukan repo publik. Ganti semua angka contoh di bawah.

```sh
uv run --locked mandor sandbox review --config pilot.json --observation run.json \
  --run-id 8100 --attempt 1 --issue 4 --pr 7 --reviewer-id 54321 \
  --store-dir ./review-store --allow-network
```

Perintah membaca ulang workflow run nyata dan memeriksa ulang scope repo/SHA
dan statusnya, kemudian mengambil issue, data PR, dan satu halaman review. Jika
status run berubah, buat hasil `observe` baru. Verifikasi menolak PR yang
berpindah head, disalin dari fork, memakai nomor issue yang merupakan PR, atau
memuat review ambigu. Satu halaman penuh (100 review atau lebih) tidak dianggap
daftar lengkap. Perintah tidak menampilkan judul, body, nama akun, patch atau log.

Keluaran JSON memuat `decision` sebagai **pengamatan**, bukan izin:
`approval_observed`, `changes_requested`, `dismissed`, `other_changes_requested`,
`stale_review`, atau `no_review`. Review keputusan terbaru dari akun pilihan
harus terikat ke commit yang benar; komentar netral bukan approval, dan approval
terdahulu tidak menimpa pencabutan. Akun reviewer harus bertipe User dan berbeda
dari author PR. Pemeriksaan ini bukan autentikasi identitas orang, bukan penilaian
semua kebijakan branch protection, dan tidak membuktikan hak rilis. Hasil impor
dapat valid walaupun review belum menyetujui PR.

Folder `--store-dir` harus baru atau merupakan direktori privat yang sebelumnya
dipakai **untuk pilihan yang sama**. Gunakan OS/account tepercaya; jangan gunakan
shared volume, symlink, database produksi, atau direktori yang ditulis program lain.
Task dan run eksternal masuk tabel observasi terpisah, bukan antrean scheduler Mandor.
Referensi task/run tersebut, bytes artefak JSON kanonis dan audit disimpan dalam
satu transaksi lokal.
Pengamatan identik berturut-turut tidak menggandakan data. Jalankan lagi setelah
perubahan review: histori tetap tersimpan, nomor observasi baru merekam hasil terbaru.
Jika terjadi konflik penulis, baca ulang dari awal. SHA-256 membantu memeriksa
integritas hasil lokal, **bukan** tanda tangan provider. Untuk keputusan yang
bergantung pada keadaan GitHub saat ini, lakukan pembacaan baru. Simpan hasil
privat bersama waktu dan operator; jangan unggah identitas atau data internal ke
issue publik. `publish_authorized` dan `release_authorized` selalu false.

Satu perubahan pengamatan menghasilkan satu event lokal `sandbox.review.observed`
di outbox, dalam transaksi yang sama. Payload hanya berisi digest scope/artefak,
nomor urut, keputusan terbatas dan `publish_authorized=false`. Replay tidak
menggandakan event. Tidak ada notifikasi eksternal dalam perintah ini.

Lanjutkan ke [notifikasi Maildir lokal](sandbox-maildir.md) dengan event_id yang dikembalikan.
