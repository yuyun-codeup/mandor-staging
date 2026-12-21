# Antrean dispatch SQLite lokal (#121)

Ini satu jalur fixture dari enqueue sampai acknowledgment, memakai **jobs**
yang sudah dibuat oleh Scheduler, **leases** yang sudah ada dan tabel
**idempotency_records**. Tidak ada broker, migrasi skema atau perubahan kuota
#120. Scope-nya proyek sintetis, bukan akses/otorisasi operator atau worker
pada staging.

## Coba dari checkout

Setelah mengikuti [setup development](../../README.md#development), jalankan:

```sh
python -m pytest -q tests/test_dispatch_queue.py tests/test_scheduler_recovery.py
ruff check src/mandor_lab/dispatch_queue.py src/mandor_lab/scheduler.py tests/test_dispatch_queue.py
```

Tes membuat database SQLite sekali pakai di direktori temp pytest dan
membukanya dari koneksi berbeda. Tidak perlu server, akun, provider atau
kredensial. Cukup hentikan pytest dengan Ctrl+C; tidak ada layanan latar atau
perubahan pada basis data Anda. Ulangi perintah untuk fixture baru. Hasil yang
diharapkan: klaim terurut, penolakan salah scope/lease, dan simulasi restart hijau.
CI repo menjalankan tes ini bersama regresi lain.

| Yang diperiksa | Hasil yang diharapkan |
| --- | --- |
| Tugas sudah jatuh tempo atau terikat waktu yang sama | Klaim maksimal 32 per panggilan, urutan waktu lalu ID; jadwal sub-milidetik tidak diambil lebih awal. Proyek lain, jenis lain, serta klaim aktif tidak ikut. Dua koneksi yang bersaing tidak mengambil job yang sama. |
| Enqueue/ack yang dikirim ulang | Enqueue memakai transaksi Scheduler untuk attempt/job/outbox yang sama. Identitas operasi berbeda atau jadwal eksplisit berubah ditolak. Ack menyimpan hasil sekali per kunci dan telah diverifikasi terhadap lease saat replay; tidak menggandakan transisi atau bukti. |
| Koneksi ditutup sebelum ada progress berikutnya | Worker kedua dapat mengambil job setelah lease job kedaluwarsa. Fence meningkat, sedangkan ack lama, owner/proyek/lease/attempt salah, dan ack setelah kedaluwarsa ditolak. |
| Launch fake diterima tetapi balasan hilang | Job UNKNOWN diambil kembali sebagai reconcile-only. Jika observasi masih hilang, job tetap menunggu; jika tersedia, status mengikuti hasil observasi. Tidak ada launch kedua dan proyek lain tidak berbagi bukti fake. |

## Cara kerja dan batas

`SQLiteDispatchQueue` mengikat satu proyek dan owner tepercaya dari pemanggil
lokal. Ia tidak menyediakan endpoint jaringan atau menerima principal dari luar.
Sewaktu klaim, transaksi SQLite memakai `BEGIN IMMEDIATE`; tabel jobs menyimpan
lease/fence khusus job. Claim job tidak menimpa lease attempt yang masih aktif.
Sebelum memproses fixture, worker dengan klaim job yang masih sah boleh
memulihkan lease attempt yang sudah kedaluwarsa dengan fence baru, tanpa
mengubah state UNKNOWN menjadi pending. Fence job diperiksa lagi dalam transaksi
transisi Scheduler sebelum fake launch. Tidak ada ack yang dianggap sukses setelah fence atau
scope tidak berlaku; lease tetap hidup selama jendela replay. Job retry dapat
diklaim kembali setelah jendela itu berakhir. Batas 32 adalah batas batch
fungsional, bukan pengukuran kapasitas atau SLA. Pengukuran SQLite dan
readiness staging nyata tetap di #34/#12.
