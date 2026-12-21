# Driver lokal multi-writer SQLite

Setelah memasang checkout (`python -m pip install -e .`), jalankan:

```sh
python -m mandor_lab.sqlite_contention --ci
```

Ini menjalankan **1, 2, 4, 8, dan 16 writer nyata** pada masing-masing database SQLite disposable. Tidak ada pilihan path database, volume eksternal, network, credential, atau provider. Untuk pengukuran lokal lain yang tetap bounded, gunakan misalnya:

```sh
python -m mandor_lab.sqlite_contention --writers 8 --operations-per-writer 4 --timeout-seconds 12
```

`--writers` opsional (default semua lima window), iterasi per writer 1–16, deadline total 1–20 detik. Mode `--ci` menetapkan dua iterasi per writer dan batas 10 detik, tanpa override. Watchdog induk membatasi umur child process, termasuk setup, pengukuran dan penulisan hasil. Setelah deadline, induk menghentikan child dengan grace teardown maksimal dua tahap 250 ms, lalu membuang direktori fixture. Induk hanya membaca laporan atomik setelah child berhenti sukses; file reguler wajib berukuran maksimal 64 KiB. Argumen di luar allowlist ditolak tanpa membaca target. Tidak ada tuning untuk memancing lock atau minimum event lock yang dianggap lulus.

## Yang sebenarnya diukur

- Setiap writer memakai thread dan koneksi SQLite terpisah. Barrier menyelaraskan awal round enqueue dan claim, tanpa mengambil lock buatan. Setiap iterasi menjalankan enqueue canonical scheduler, pengulangan key yang sama, dan satu claim canonical queue. p50/p95/p99 adalah nearest-rank **latensi operasi berhasil** dari sebelum percobaan pertama sampai hasil, termasuk busy wait dan retry, bukan durasi memegang lock. Semua timing merupakan observasi host saat itu dan bisa berbeda tiap run.
- `lock_busy_events` adalah jumlah error SQLite BUSY/LOCKED yang terlihat (busy timeout 10 ms), `explicit_retries` adalah jumlah pengulangan yang dijadwalkan. Percobaan dibatasi; kegagalan selain contention tidak dicatat sebagai lock. Nol konflik sah. Measurement tidak menyatakan throughput produksi/angka SLA.
- Seusai writer selesai dan koneksi ditutup, satu worker pengganti membuka ulang SQLite, mengambil kembali job dalam proyek recovery yang lease-nya sengaja disusun sudah kedaluwarsa, menaikkan fencing token job dan attempt, menolak worker lama, lalu melakukan satu dispatch fake dan mengulang acknowledgment tanpa efek tambahan. Waktu recovery mencakup buka ulang, takeover, dispatch/ack fake dan pemeriksaan; bukan menunggu TTL atau simulasi crash antar-host.
- Job workload hanya diuji sampai **claim**, bukan dieksekusi; satu dispatch fake khusus recovery terpisah. Duplikasi dideteksi dari claim job ID dan pencocokan jumlah/baris attempt/job/outbox/audit dengan workload unik yang diharapkan. Bukti yang keluar hanya agregat, bukan ID, path, SQL input, payload, atau trace.
- Run selesai dengan exit 0 hanya jika invariant semua window lulus; ketidakcocokan, timeout atau kegagalan driver exit 1. Argumen tidak valid exit 2.

## Bukti CI

Workflow **Concurrent SQLite writer fixture** menjalankan command yang sama dan mengunggah JSON agregat plus SHA checkout. CI utama ikut menguji penolakan path, cleanup setelah sukses/timeout dengan file parsial, laporan rusak/terlalu besar, batas konfigurasi dan semantik retry. SHA checkout pada PR dapat berupa merge commit sementara. Laporan dijamin lokal (`evidence: "automated-local"`), **bukan** sampel 5 menit staging/prod #12/#53, percobaan migration, atau keputusan PostgreSQL.

Harness serial dan window contoh tetap terpisah, lihat [protokol contention SQLite](sqlite-contention-evidence.md).
