# Verifikasi berkas dengan managed process lokal

Profil `sha256-file-v1` menjalankan **satu child Python nyata** pada Linux atau
macOS untuk memeriksa isi satu berkas reguler yang dipilih operator. Pilih
berkas proyek nonrahasia berukuran maksimal 1 MiB, beserta digest SHA-256
**isi berkas** yang telah direview. Ini bukan commit SHA Git. Child membaca
descriptor terbuka, tidak menjalankan/mengimpor berkas masukan, tidak memakai
shell, tidak menerima perintah pengguna, dan tidak mewarisi environment,
kredensial, atau output terminal. Ini bukan coding agent atau provider cloud.

Contoh dari checkout yang sudah dipin: pilih berkas nonrahasia dan digest
resminya dari hasil review terpisah, lalu jalankan:

```sh
uv run --locked mandor managed-process \
  --state-dir ./pilot-local-state --project sandbox-project --key review-01 \
  --input ./reviewed-acceptance.txt --sha256 "$EXPECTED_CONTENT_SHA256"
```

Di luar checkout, gunakan wheel yang cocok dan ganti awalan perintah dengan
`uvx --offline --from /path/absolut/mandor.whl mandor managed-process`; ganti
nama wheel contoh dengan nama wheel aktual. Tes distribusi menjalankan kedua
entrypoint ini, termasuk verifikasi receipt replay tanpa child kedua.

Direktori state harus baru atau privat (mode 0700), khusus untuk pilot ini,
ditaruh di parent tepercaya yang dikuasai operator; jangan gunakan direktori
database staging, direktori bersama, atau symlink. File masukan boleh berada
di lokasi milik operator dan tidak boleh symlink pada komponen akhir. JSON
keluaran memuat digest, PID child, exit code, status dan apakah hasil dibaca
ulang. Jangan jadikan PID sebagai identitas untuk membunuh proses. Hasil ini
menunjukkan eksekusi lokal, bukan panggilan ke GitHub, bukti staging, atau
persetujuan publish/release.

Satu project dan key mengklaim satu digest. Pemakaian ulang key/digest yang
sama hanya membaca receipt lama, tidak memverifikasi ulang file yang kini
mungkin berbeda; digest lain dengan key sama ditolak. Untuk menjalankan
pemeriksaan baru, pilih key baru secara sengaja. SQLite mencatat klaim sebelum
spawn dan hasil akhir dengan audit dalam transaksi. Jika parent mati sesudah
klaim, hasil konservatif `unknown` dipertahankan pada restart; jangan otomatis
menjalankan ulang. Child melewati deadline akan dihentikan, dan kegagalan
digest, timeout, atau ketidakpastian tidak mengotorisasi release.
