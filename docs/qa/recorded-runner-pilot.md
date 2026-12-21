# Pilot GitHub terekam dan runner sintetis

Setelah memasang checkout Mandor (`python -m pip install -e .`), jalankan:

```sh
python -m mandor_lab.recorded_runner_pilot
```

Perintah tidak menerima argumen, repo, path atau credential eksternal. Semua HTTP berasal dari satu cassette fixture lokal melalui **RecordedHttpTransport** konkret. Satu respons POST exchange diambil dari cassette; itu **bukan** permintaan jaringan, handshake live, atau mutasi SCM. Tidak ada merge, publish, deploy, atau pengambilan secret. Python hanya memakai SQLite disposable dan runner sintetis yang tidak menjalankan perintah worker.

## Bukti dari jalur terpadu

1. Snapshot topology dummy yang sudah direview berasal dari **ConfigTopologySnapshot** dan config aktif. Adapter canonical #10 memeriksa dummy token reference yang dipin dan belum kedaluwarsa menurut jam fixture, capability read dan reviewed-head pin, ID instalasi/repo, task yang masih open, scope, dan HEAD yang cocok.
2. Hasil read task dan pin tersebut mengisi task/run SQLite: ID task, digest judul fixture, revision/version konfigurasi, ID serta alias repo, ref, reviewed head, dan nomor issue disimpan pada binding run. Tidak ada token reference atau isi respons dicatat di laporan. Metadata dari pin yang sama mencapai **RunnerRequest**; regression memeriksa request pada runner yang benar-benar menerima launch.
3. Journey dispatch/callback/reopen menggunakan pilot #116 yang sama. Record mengikat pin dan task sesudah SQLite dibuka ulang; rebind, drift atau penghilangan pin ditolak. Dispatch ambigu tetap UNKNOWN sampai completion fixture yang sah, lalu rekonsiliasi ke SUCCEEDED. Hanya satu attempt dan satu acceptance, dua delivery unik, tanpa efek atau launch ganda.
4. Target drift, ref token yang salah/expired, capability GitHub/runner hilang, identity repo drift, dan scope task salah berhenti **sebelum** file run dibuat atau launch dipanggil. Hasil JSON per kasus hanya hitungan, status dan reason code; `publish_authorized` selalu false. Kegagalan ekspektasi exit 1 tanpa isi exception.

Workflow **Recorded GitHub runner pilot** menjalankan perintah pemilik dan menampilkan hasil sintetis. **CI** menjalankan regression dan pilot lama. Ini bukti verifikasi lokal, bukan pengujian provider sebenarnya, durabilitas antar-host, otorisasi publish, atau readiness produksi. #13 masih membutuhkan sandbox provider yang dipilih dan izin terpisah, serta #12.
