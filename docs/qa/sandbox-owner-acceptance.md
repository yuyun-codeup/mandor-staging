# Uji pemilik: apa yang sebenarnya dipakai?

Simpan target, konfigurasi, laporan dan sign-off di direktori privat, **bukan** di issue publik. Jalankan perintah dari revisi yang sama. Catat secara terpisah (1) hasil mesin CI offline, (2) apa yang Anda amati pada target sandbox asli dan (3) keputusan rilis. Satu kolom tidak menggantikan yang lain.

## Buka observasi GitHub Actions dalam ReUI

Gunakan konfigurasi target yang Anda periksa sendiri dan laporan JSON dari `mandor sandbox observe` (#202). Dari GitHub sandbox, catat ID run dan nomor percobaan yang Anda jalankan. **Jangan menurunkan target yang diharapkan dari laporan itu sendiri.** Pastikan project, ID numerik repo/workflow, branch dan SHA dalam konfigurasi sesuai target. Lihat [cara menyiapkan aset operator](../ui/operator-desk.md#dari-checkout-bersih); jangan memakai ZIP screenshot/preview atau aset dari revisi berbeda.

```sh
uv run --locked python -m mandor.dashboard \
  --sandbox-config "$PRIVATE_DIR/config.json" \
  --sandbox-observation "$PRIVATE_DIR/observation.json" \
  --project "$PROJECT" --expected-run-id "$RUN_ID" --expected-attempt "$ATTEMPT" \
  --role auditor --assets "$ASSETS"
```

Buka URL privat yang dicetak di komputer yang sama. Di **Sandbox observation**, cocokkan 12 karakter awal commit, nomor percobaan dan status dengan halaman run GitHub. File dibandingkan dengan **SHA lengkap**, bukan potongan yang ditampilkan. Status *Succeeded* berarti job penerimaan yang dilaporkan berhasil, bukan semua fitur berjalan atau rilis disetujui. Periksa *Release on hold*. Ctrl+C menutup sesi. Untuk membaca laporan baru, jalankan launcher baru.

Mode ini tidak membutuhkan database contoh maupun database staging. Tidak ada koneksi keluar, polling, start/retry job, persetujuan, atau publish. Mandor membaca dua file lokal terpilih sekali, dari direktori tepercaya milik operator. File ini bukan bukti bertanda tangan. Peran harus operator, auditor atau project admin pada workstation lokal; ini **bukan** login untuk server multi-user. Pasangan project, repo, SHA, branch, workflow, run dan attempt yang berbeda ditolak sebelum sesi dibuka. ID repo/run, nama, path, log serta isi event mentah tidak masuk DTO browser. Tidak ada task atau state lifecycle yang dibuat dari laporan ini. Jalur [SQLite backup tersegel](../ui/operator-desk.md) tetap terpisah.

## Matriks penerimaan

Baseline: fitur pada `da7f520c` ditambah target kerja #200–#204. Issue lanjutan adalah **pekerjaan**, bukan bukti fitur sudah tersedia. Periksa PR dan hasil aktual pada SHA yang dipilih.

| Bagian | Uji yang bisa dipilih / hasil yang patut dicari | Batas dan pekerjaan yang belum dibuktikan |
| --- | --- | --- |
| Paket, CLI dan plugin | Dari checkout `uv run --locked mandor --version`; dari wheel lokal tepercaya `uvx --offline --from /path/to/wheel mandor --version`. Di DB registry privat, [install, enable, pin, rollback, disable, uninstall](../plugins.md); buka ulang dan periksa revisi. | Ini paket dan registry sebenarnya. Bukan publikasi PyPI atau loader plugin pihak ketiga; operasi fake-tracker tetap fixture. |
| GitHub SCM dan runner sandbox | #200/#201/#202: gunakan satu repository dan workflow yang dipin; operator memulai workflow sandbox sendiri. Baca hasil HTTPS lewat CLI; cocokkan commit, run dan attempt; ulang pembacaan tanpa memulai workflow kedua. | Observasi bukan launch oleh Mandor, penerbitan PR, eksekusi coding agent, atau GO. Rekaman `mandor provider-pilot` tetap fixture. Tracker dan review nyata: #207. |
| Desk operator | Buka mode observasi di atas dan cocokkan hasil. Secara terpisah periksa tasks/runs/review/audit/outbox dari backup SQLite tertutup dan tersegel melalui [desk lokal](../ui/operator-desk.md). | Tidak ada fallback fixture atau query ke DB live; desktop browser owner perlu mengecek keterbacaan dan navigasi sendiri. |
| Managed process, scheduler dan lease | [Kontrak runner](../managed-runner-contract-evidence.md), [worker-pool](../operations/worker-pool-watch.md) dan tes queue/Ruff memakai record lokal, lease, fencing dan jalur recovery. | Record launch sintetis bukan proses OS atau agen vendor. Jalur OS terkendali #205; SLA restart/concurrency butuh pengukuran staging. |
| Orca | [Orca](../integrations/orca.md): `doctor` memeriksa setting, `snapshot` memvalidasi data rekaman; dengan profil lokal terisolasi dan versi yang didukung, `status --allow-local-read` memeriksa status dan registrasi satu repo pada desktop yang memang sudah berjalan. | Bukan pembuatan worktree, pembacaan daftar worktree desktop global, atau launch agent. Demo fixture tidak memverifikasi desktop pemilik. #209. |
| Specify | [Workflow/step](../specify-workflows.md): `inspect`/ekspor kanonik mengimpor definisi lokal sebenarnya; start/status menyimpan pin, pause dan step dalam SQLite; CLI upstream terpin memvalidasi definisi dalam CI. | `SIMULATED` bukan eksekusi phase coding. Tidak ada arbitrary shell/agent step atau auto-approve. Verifikasi operator terpisah #209. |
| Artefak, retensi, backup | [LocalObjectStorage](../operations/object-storage.md) menyimpan bytes asli di disk dan metadata SQLite, memvalidasi digest saat baca. Coba direktori disposable dan buka ulang. | Fake object storage bukan S3/layanan eksternal; put/get provider terisolasi #208. Retensi dan restore staging perlu bukti #12/#53. |
| Multi-project, role dan quota | [Paket penerimaan lokal](owner-feature-pack.md): uji penolakan project lain, kuota durable dan recovery; di desk pertukaran peran harus memerlukan sesi baru, bukan input browser. | Tidak membuktikan IAM/deployment multi-tenant. Uji akun/peran staging terpisah. |
| Callback, delivery, observability | Uji kontrak recorded untuk callback ambigu/duplikat, trace, audit, dead-letter, tanpa retry launch membabi buta. Tinjau hasil queue/outbox yang benar-benar tersimpan di desk SQLite. | Tidak ada inbound webhook live dari tampilan observation, atau pengiriman eksternal dari fake notifier. #210 menguji jalur notifikasi sandbox. |
| Review, publish dan multi-repo | Tes policy/gate, topology dan simulasi publish membuktikan HOLD/denial pada drift. Cocokkan hasil yang direview dengan commit dan artifact; UI tidak bisa menyetujui. | #207/#211 mencakup observasi review dan proposal sandbox. Tidak ada garansi atomic publish lintas repo atau merge otomatis. |
| Operasi dan rilis | [Rehearsal staging](qa2-regression-rehearsal.md) dan [catatan keputusan](../operations/release-decision-record.md): backup/restore terisolasi, rotasi referensi, latihan recovery dan pengukuran contention/SLO. | #12/#53 untuk staging nyata; #13 untuk provider; #36 untuk keputusan dua orang atas kandidat, target, jendela dan rencana rollback. CI hijau serta uji visual tidak menggantikan sign-off. |
