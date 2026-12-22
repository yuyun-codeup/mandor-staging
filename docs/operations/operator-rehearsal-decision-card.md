# Kartu keputusan operator Mandor

**HOLD.** Ini daftar keputusan, bukan perintah, bukti, atau persetujuan.
Tes owner, driver #139, dan [preflight observasi #147](operator-observed-preflight.md) hanya untuk target lokal disposable. Preflight tetap HOLD dan tidak menggantikan penunjukan target staging yang berwenang.

| Gerbang | Yang sudah ditetapkan dalam panduan | Keputusan yang tetap diperlukan |
| --- | --- | --- |
| Rehearsal staging tanpa provider [#12](https://github.com/yuyun-codeup/mandor-staging/issues/12) / [#53](https://github.com/yuyun-codeup/mandor-staging/issues/53) | [QA-2](../qa/qa2-regression-rehearsal.md#runbook-rehearsal-staging-yang-aman) memakai target terisolasi, provider dan publish nonaktif, stop conditions, dan evidence per skenario. [Protokol contention](sqlite-contention-evidence.md#reproducible-rehearsal) mendeskripsikan 1/2/4/8/16 writer, 5 menit per window, dan campuran transaksi tulis pendek, replay idempoten, outbox, dan query read model. Ambang yang dirujuk di sana provisional; tidak ada ambang baru di sini. | Operator/reviewer harus mengidentifikasi dan menyetujui target, jendela, serta driver atau prosedur workload 5 menit yang bisa diulang. Driver/prosedur yang telah disetujui dan baseline untuk menilai kelayakan masuk pilot belum tercatat di bukti publik ini. Setelah rehearsal yang berwenang, reviewer dapat menilai kelayakan **mengajukan** pilot dari evidence dan blocker, bukan mengizinkan pilot. |
| Otorisasi sandbox [#13](https://github.com/yuyun-codeup/mandor-staging/issues/13) | Hasil fixture dan kelayakan mengajukan pilot tidak memberi izin mengakses provider nyata. #13 terpisah dari rehearsal provider-disabled dan bergantung pada #12. | Pemilik memilih sandbox, scope, operator dan izin yang terpisah sebelum tindakan provider. Tidak ada sandbox/pilot yang dijalankan atau disetujui lewat kartu ini. |
| Keputusan rilis [#36](https://github.com/yuyun-codeup/mandor-staging/issues/36) | [Formulir keputusan rilis](release-decision-record.md#keputusan-dan-eskalasi) membedakan bukti fixture, staging, dan pilot. Hasil pilot bukan keputusan promosi. | Review bukti kandidat/target/jendela, blocker, rollback, serta persetujuan pemilik dan reviewer independen melalui proses terpisah. Sampai itu tercatat, rilis tetap HOLD. |

**Batas pengukuran.** [Driver fixture #139](sqlite-concurrent-writers.md)
mengukur SQLite disposable dengan deadline total maksimal **20 detik**
(**10 detik** pada `--ci`), bukan 5 menit per window staging. Rehearsal yang
benar-benar dijalankan dapat mengamati latensi/lock/retry pada workload yang
disetujui, hasil recovery/fencing serta duplikasi dalam run itu, dan hasil
drill terisolasi yang dicatat. Ia tidak membuktikan rolling SLI **7 hari**
(queue/reconcile dan outbox) atau **30 hari** (storage, recovery, audit),
maupun kepatuhan retention. [Target SLO/retention](../production-readiness.md#slo-provisional-dan-retention)
masih provisional dan memerlukan pengukuran sepanjang window yang relevan,
bukti retention, dan owner; jangan menggantinya dengan satu sesi atau angka
fixture.

Jika persetujuan atau bukti belum ada, catat pending/HOLD. Tempatkan SHA/run,
target, perintah, metrik agregat, audit, dan persetujuan yang benar-benar terjadi
di catatan perubahan akses terbatas sesuai [QA-2](../qa/qa2-regression-rehearsal.md#evidence-record-satu-per-skenario).
Bagikan hanya status yang telah ditinjau di tracker publik.
