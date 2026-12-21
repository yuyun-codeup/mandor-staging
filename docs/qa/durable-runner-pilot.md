# Pilot runner durable dengan fixture sintetis

Siapkan checkout lokal dengan `python -m pip install -e .`, lalu jalankan:

```sh
python -m mandor_lab.runners.pilot
```

Perintah ini tidak mengambil argumen, melakukan network/subprocess, membaca kredensial, membuka repo SCM, melakukan publish/deploy, atau memanggil provider. Semua input tetap sintetis. Nomor PR di envelope adalah pengenal fixture, bukan PR asli. SQLite dibuat di direktori temp baru dan dibuang setelah run. Output JSON agregat berlabel `synthetic-only`; kegagalan keluar 1 dengan kode tetap tanpa trace/data internal.

## Apa yang dibuktikan

1. Scheduler menyimpan task/run/step yang terikat scope, attempt, lease, job dan outbox intent. Pemilihan runner membutuhkan LAUNCH, STATUS, CALLBACK tanpa fallback tersirat.
2. ManagedProcessRunner fake menerima satu launch. Saat hasil accept ambigu, tape SQLite merekam referensi opaque, sementara scheduler melaporkan **UNKNOWN**. Wake-up terverifikasi hanya memberi acknowledgment; tidak menyelesaikan atau meluncurkan attempt.
3. Setelah koneksi SQLite ditutup/dibuka dan runner dibuat ulang, attempt dan referensi yang sama ditemukan. Penerima WakeupReconciler memvalidasi tanda tangan fixture, scope proyek/PR/attempt, dan masa berlaku. Ledger SQLite memisahkan replay identik dari pengenal atau nonce yang diikat ulang. Receipt dan audit input disimpan bersamaan, tanpa payload mentah, signature atau key.
4. Completion yang valid merekam observasi terminal untuk handle terkait, bukan langsung melakukan mutasi attempt. Setelah reopen lagi, scheduler mengamati tape dan menerapkan hasil ke attempt yang sama; tidak ada launch kedua. Audit akhir dapat dilengkapi sesudah reopen jika terjadi penghentian di antara transisi dan audit. Run default menghasilkan satu attempt, satu acceptance, dua delivery unik, `unknown` sebelum evidence, dan `succeeded` setelah rekonsiliasi.

Tes CI juga memeriksa capability/scope yang tidak cocok, nonce/delivery konflik, expiry, handle salah, hasil terminal yang konflik, kegagalan proses normal, serta retry audit tanpa menaikkan versi attempt. Tape hanyalah model lokal untuk respons yang direkam, bukan database provider, executor sebenarnya, implementasi webhook, atau janji durabilitas antar-host. Reopen terjadi dalam perintah yang sama dengan koneksi dan instance runner baru. Tidak ada klaim rotasi kredensial, kondisi post-lease panjang, produksi, atau staging/provider (#12/#13/#53).

## Bukti

Workflow **Durable runner fixture pilot** menjalankan entry point yang sama dan mencatat JSON agregat. Workflow **CI** menjalankan suite regression termasuk entry point dan denial. Gunakan hanya hasil GitHub Actions dari SHA yang dilaporkan untuk bukti QA.
