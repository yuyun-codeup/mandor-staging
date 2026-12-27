# Notifikasi Maildir lokal dari event review yang sudah committed

Mandor dapat mengirim satu pesan RFC 5322 ke **Maildir lokal privat** di Linux/macOS.
Ini bukan SMTP, pager, notifikasi eksternal, atau bukti pengiriman ke manusia.
Tidak ada koneksi jaringan, token, atau alamat penerima eksternal. Jangan mengarahkan
Maildir ini ke proses sinkronisasi/penerusan otomatis atau drive bersama.

1. Jalankan [impor review sandbox](github-sandbox-review.md) sampai berhasil. Ambil
   `event_id` dari hasil CLI. Event sudah ada dalam transaksi yang sama dengan
   artefak/audit. Simpan konfigurasi dan store privat yang sama untuk langkah berikut.
2. Pilih **folder baru** di bawah direktori milik operator yang tidak bisa ditulis
   orang lain. Perintah ini membuat dan mengikat satu Maildir ke project/store.
   Folder email yang sudah ada tidak boleh digunakan.

```sh
uv run --locked mandor sandbox notify-init --config pilot.json --store-dir ./review-store \
  --maildir ./review-mail --confirm-local-maildir

uv run --locked mandor sandbox notify --config pilot.json --store-dir ./review-store \
  --maildir ./review-mail --event-id '<event_id dari sandbox review>'
```

Buka pesan lokal di `review-mail/new/`. Isi hanya status terbatas, digest artefak,
nomor urut, dan penanda tidak berwenang publish/release. Tidak ada nama reviewer,
judul PR, body issue, log, atau isi file. Mandor memeriksa ulang scope store, hash
artefak, audit dan binding direktori sebelum menulis.

- `delivered` atau `reconciled`: satu receipt tersimpan. `already_delivered`:
  jangan membuat pesan kedua walaupun pembaca sudah menghapus pesan.
- `retryable`: kegagalan diketahui sebelum pesan dipublikasikan ke Maildir;
  jalankan perintah yang sama jika penyebab sudah diperbaiki. Setelah tiga percobaan
  gagal, event masuk `dead_letter`. Tidak ada loop kirim otomatis.
- `unknown`: proses terdahulu mungkin sudah mengirim. Jalankan perintah yang sama
  untuk **rekonsiliasi tanpa pengiriman ulang** jika pesan asli masih ada di
  `new/` atau sudah dipindah ke `cur/`. Tidak pernah mengirim ulang secara buta.
  Tahan jika hasil tidak dapat dipastikan; periksa catatan privat operasional.
- Direktori harus eksklusif bagi operator; marker atau inode direktori yang berubah,
  symlink, data asing dan kotak surat melebihi batas inspeksi ditolak. Simpan store
  dan mailbox di filesystem lokal yang mendukung fsync, flock, dan hard link.
