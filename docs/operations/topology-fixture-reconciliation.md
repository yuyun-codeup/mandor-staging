# Rehearsal topology dan rekonsiliasi repo (fixture)

[Issue #119](https://github.com/yuyun-codeup/mandor-staging/issues/119) mendukung [#29](https://github.com/yuyun-codeup/mandor-staging/issues/29), tetapi tidak mengaktifkan mode publish atau atomic multi-repo. Semua input adalah fixture immutable. Simulator tidak membaca file target, Git atau network, tidak memakai kredensial, tidak memberi persetujuan, dan tidak mengeksekusi retry/rollback pada sistem nyata.

```sh
python -m pip install -e '.[dev]'
python -m mandor_lab.topology_rehearsal
pytest tests/test_topology_rehearsal.py tests/test_repo_topology.py tests/test_config_topology.py
```

CLI tidak menerima argumen atau path. Skenario bawaan menghasilkan satu JSON deterministik untuk sukses, parsial, UNKNOWN, retry, rekonsiliasi, rollback dan drift. Tes CI menjalankan CLI yang sama dua kali dan memeriksa hasilnya identik. Exit 0 berarti demo menghasilkan laporan, bukan bahwa tiap skenario sukses atau sistem siap rilis. Exit 2 berarti argumen ditolak tanpa mencetaknya.

## Model dan bukti

Gunakan `FixturePlan(reviewed, initial_marker, steps)` dan `simulate(plan, observed, events)`. Tuple langkah dan event harus immutable; maksimum delapan repo, delapan langkah, dan 32 event. Scope/revisi/alias dummy memakai awalan `fixture-`, sedangkan ref memakai `refs/fixture/`. Pin penuh memakai kontrak `ReviewedTopology` yang sudah ada. Satu primary saja boleh menjadi target, bukan dependency atau repo di luar topology. Simulasi parsial berasal dari beberapa langkah virtual pada **primary yang sama**, bukan perubahan lintas repo. Perubahan pin, ref, role, project atau revisi memblokir persiapan dan setiap event berikutnya. Urutan pin yang semata-mata berbeda tidak dianggap drift.

`fixture-marker-…` adalah penanda keadaan dalam model, terpisah dari reviewed Git head. Marker sebelum dan sesudah setiap langkah harus unik di rencana. Event advance menunjuk langkah berikutnya (1-based) dan memasok outcome sintetis, bukan perintah. Event reconcile/rollback memasok observasi marker dari fixture, bukan status yang ditebak dari timeout atau bukti provider.

| Skenario | Hasil yang harus terlihat |
| --- | --- |
| Pin cocok, semua langkah sukses | `succeeded`, semua langkah virtual terhitung |
| Satu langkah sukses, sisanya belum dijalankan | `partial`, jumlah langkah yang sudah berubah tetap terlihat |
| Hasil ambigu setelah langkah sebelumnya | `unknown`, gagal tertutup; advance dan rollback ditolak sampai ada rekonsiliasi yang cocok |
| Marker rekonsiliasi sama dengan sesudah/sebelum langkah | Catat sebagai applied sekali, atau masuk `retryable` bila percobaan masih tersedia. Bukti hilang atau marker tidak berkaitan tetap UNKNOWN |
| Reject eksplisit atau rekonsiliasi memastikan belum berubah | Paling banyak satu retry **yang dituliskan sebagai event** per langkah; jika habis, `recovery_required` bila langkah sebelumnya sudah berubah, atau `failed` bila tidak ada yang berubah |
| Rollback setelah perubahan parsial diketahui | Hanya jika marker cocok dengan perubahan terakhir yang diketahui dan topology masih cocok. `rolled_back` menghapus prefix perubahan dari **model saja** dan melaporkan jumlahnya; marker salah tidak menghapus apa pun |
| Drift di tengah proses | `blocked`; jumlah perubahan yang diketahui dan status UNKNOWN yang belum selesai dipertahankan. Tidak ada retry atau rollback dari skenario yang sudah diblokir |

Laporan berisi status, hitungan, jenis transisi dan kode alasan per event. Tidak mencantumkan alias, ref, marker, SHA, alamat, atau payload. `external_effects` dan `cross_repository_atomic` selalu `false`. `recovery_needed` menandai UNKNOWN, recovery yang diperlukan, atau drift setelah ada perubahan yang diketahui. Ini bukan representasi hasil operasional. #29 tetap terbuka untuk bukti operasional, kebijakan dan keputusan mode atomik.
