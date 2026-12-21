# Paket E2E pemilik dengan fixture sintetis

Dari checkout Mandor yang sudah diinstal (`python -m pip install -e .`), jalankan satu perintah:

```sh
python -m mandor_lab.owner_e2e
```

Program ini menggunakan adapter fake Mandor langsung dalam proses lokal, bukan mengoperasikan CLI provider, akun, repo Git, atau staging. Tidak menerima parameter, path eksternal, perintah worker, atau kredensial. Setiap skenario membuat direktori temporer miliknya sendiri; graf recovery memakai SQLite memori dan skenario restart memakai SQLite serta artefak sintetis dalam direktori itu. Database dan artefak ditutup dan dibuang setelah tes. Publish hanya memindahkan pointer `LocalScm` di memori **setelah** approval fixture, gate, reviewed head, dan digest artefak terikat pada record proyek yang sama dan bytes artefak terverifikasi. Ini perakitan fixture, bukan jalur publish aplikasi atau format approval kanonis. Ini tidak memberi otorisasi publish/merge/deploy.

Keluaran JSON v1 memuat `evidence: "synthetic-only"`, `passed`, dan nama/status setiap skenario. Kegagalan tes dicatat sebagai kode tetap, tanpa exception text, path, log, audit payload, atau kredensial; proses keluar 1, tetapi tetap mencoba skenario lain. Denial yang diharapkan adalah **lulus**, dan denial yang salah atau justru diterima adalah **gagal**. Masukan CLI yang tidak didukung keluar 2 tanpa menampilkannya.

## Matriks cakupan paket

| Skenario / fitur | Benar-benar diuji lewat perintah ini | Belum diuji lewat perintah ini |
| --- | --- | --- |
| `owner_task_to_reviewed_publish` | Fake tracker mengisi task; scheduler menyimpan attempt, lease, job, dan replay idempotency; fake dispatch/runner menghasilkan hasil; SQLite dan local artifact lolos verifikasi setelah database dibuka kembali; gate/review fixture mengikat reviewed head dan digest artefak sebelum mengizinkan publish fake; task, run, step, dan hasil persist; audit ada; notifier gagal sekali, retry berhasil, replay tidak menggandakan kiriman | Sinkronisasi tracker/SCM asli, identitas reviewer nyata, signed webhooks, transport aplikasi operator, publish eksternal |
| `dispatch_retry_and_reconcile` | Kegagalan sebelum accept aman diulang. Kegagalan sesudah accept masuk UNKNOWN; reconciliation mengamati operasi yang sama tanpa launch ulang. Callback duplikat tidak mengubah attempt; callback out-of-order ditolak. | Network, konsistensi provider, timeout nyata, failover antar-host, eksekusi subprocess atau cloud runner |
| `publish_and_artifact_denials` | Publish tanpa approval ditolak; target yang sudah berubah tidak dimutasi; artefak yang hilang dilaporkan gagal | Perubahan cabang di remote, publikasi/deploy, verifikasi object storage eksternal |
| `review_binding_denials` | Digest atau reviewed head yang tidak cocok ditolak sebelum pemanggilan FakePublisher. Artefak yang hilang menghentikan jalur publish meski ada approval; ref tidak berubah, operasi tetap queued, tidak ada event publish. | Integrasi kebijakan review dari aplikasi/operator, provenance provider, otorisasi produksi |
| Fitur lain di roadmap | Tidak diklaim oleh paket ini | Dashboard/ReUI, multi-project/roles/quotas, workflow catalog, wake-up callback, backup/restore dan contention staging, observability lanjutan, release readiness |
| Provider asli, #12/#13/#53 | Tidak dicakup | Latensi, rate limits, recovery dan keamanan lintas provider, bukti staging nyata, sign-off/go-no-go |

QA-1/fondasi (#7) dan tes security/reliability (#9) tetap terpisah dan berjalan di CI utama. Matriks ini tidak mengklaim seluruh tes tersebut dijalankan oleh paket satu-perintah.

## Bukti GitHub CI

Workflow **Owner synthetic E2E** menjalankan perintah yang sama dan mencetak setiap hasil skenario. Alur utama **CI** juga menguji entry point dan exit code keberhasilan/kegagalannya, sanitasi laporan, dan pembersihan fixture. Catat head SHA dan link run jika memakai hasil sebagai evidence QA; labelkan selalu **synthetic-only**. Paket ini tidak menutup #12, #13, atau #53.
