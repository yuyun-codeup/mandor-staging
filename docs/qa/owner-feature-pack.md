# Paket uji fitur pemilik Mandor (#134)

Jalankan **13 grup fixture sintetis**, bukan uji provider nyata atau
persetujuan rilis. Untuk membuka dashboard interaktif tanpa menjalankan
seluruh paket tes, ikuti [panduan preview ReUI pemilik](../owner-preview.md). Ini mengumpulkan jalur existing dari #108/#109 dan #119–#128,
tidak membuat skenario fitur baru. Gunakan checkout bersih, Python 3.11, dan uv versi yang dipin di `pyproject.toml`.
Paket dijalankan pada host **POSIX** (Linux/macOS), bukan Windows native.
Untuk paket lengkap, siapkan Git, Node **24** dan Chromium Playwright.
CI membuktikan jalur berikut pada Ubuntu; Windows native tidak diuji dan ditolak.

```sh
uv sync --locked --python 3.11 --group browser
uv run --locked --group browser python -m playwright install chromium
uv run --locked --group browser python tools/run_owner_feature_tests.py --report ../mandor-feature-report.json
```

Di runner Linux yang belum punya paket sistem Chromium, instal via
`uv run --locked --group browser python -m playwright install --with-deps chromium`. Pemasangan tool dan
langkah **build preview** memakai registry dependensi; fitur yang diuji tidak
mengakses provider atau jaringan luar. Browser membuka aset melalui
loopback saja. Tidak perlu credential provider atau akun Mandor.

Pilihan contoh untuk tes yang tidak memerlukan browser:

```sh
uv run --locked python tools/run_owner_feature_tests.py --feature queue --feature quota --report ../mandor-queue-quota.json
```

Tanpa `--feature`, seluruh grup fixture terdaftar dijalankan. Tulis ke nama
laporan baru atau hilangkan `--report` untuk JSON di stdout. CLI mencatat
`run_id` lokal, SHA lengkap commit, jumlah kasus dan status tiap grup.
`passed` menyatakan tes/witness yang ditetapkan ada dan lulus.
`failed` berarti tes/launcher/evidence hilang, gagal atau melewati batas waktu.
`skipped` berarti grup tidak dipilih atau setup gagal sebelum grup jalan;
setup gagal tetap exit nonzero. Exit 0 berarti *grup terpilih* lulus, bukan
semua fitur Mandor, bukan staging, dan bukan GO. Pernyataan
`implemented_fixture_pack_complete` hanya true bila seluruh grup terdaftar
lulus dalam satu run; daftar `pending` tetap pending.

Runner membaca tracked Git HEAD ke direktori sementara, tidak memodifikasi
checkout. Setiap suite kecil punya batas waktu dan bukti yang diperiksa;
kode 0 saja tidak cukup jika tes wajib tidak ikut berjalan atau laporan kosong.
Preview memakai builder dan launcher #109 yang sudah ada, termasuk verifikasi
manifes SHA, Chromium desktop/narrow, dan penolakan bundle rusak. Semua
database, bundle/screenshot sementara dan fake data dibersihkan ketika komando
selesai. Ctrl+C menghentikan grup proses yang dimulai oleh paket pada host POSIX, termasuk launcher preview.

## Matriks fitur dan batas

| Grup | Fitur / issue | Bukti fixture yang dijalankan sekarang | Apa yang masih belum dibuktikan |
| --- | --- | --- | --- |
| `preview` | ReUI operator #27/#72, paket owner #109 | Build terpin, launcher loopback dan smoke browser plus model baca UI | Perangkat fisik, role/akses live, visual sign-off staging |
| `owner-e2e` | Alur Mandor dasar #7, owner pack #108 | CLI E2E existing: task → run → artifact → review → simulated local/fake publish; recovery dan kasus ditolak | Perilaku provider/publish **nyata**; fixture hanya menulis fake state disposable |
| `queue` | Scheduler #5, harness #75/#102, klaim #121, driver lokal #139, scaling #34 | Klaim bounded, fencing/restart, UNKNOWN, laporan sintetis, dan **satu** tes entry point concurrent writer `--ci` yang sudah ada | Throughput serta pengukuran 5 menit per window di staging, bukan SLA |
| `quota` | Isolasi #28, persistence #120 | Policy/usage/receipt tahan reopen, penolakan antar proyek dan reservasi concurrent | Role lingkungan nyata, rollout multi-project |
| `topology` | Batas GitHub fixture #10, topology #29/#119 | Rekonsiliasi/pin topology, drift, partial, rollback sintetis, capability GitHub terekam | Perilaku GitHub live atau akurasi rollback lintas repo; integrasi recorded runner #132 terpisah |
| `artifacts` | Penyimpanan #32/#71, batch migration #115, review digest #126 | Restore/batch/idempotency fixture dan object-review verified/denied melalui test existing | Endpoint object store, kebijakan retention dan recovery dari storage nyata |
| `incident` | Tabletop #125 | Recovery/HOLD, kasus gagal/UNKNOWN dan handoff yang terikat bukti sintetis | Latihan pager/rollback staging dan persetujuan operator |
| `policy` | Bukti fixture #101, simulasi policy #128, parent #30 | Default/manual HOLD, scope/role/drift/capability/expiry/brake, kandidat lengkap tetap HUMAN_REVIEW_ONLY/HOLD | Policy live, canary, enablement, release authority |
| `runner` | Kontrak #11, wakeup #35, restart pilot #116 | Runner dummy, callback/ack scoped dan replay/reconcile tanpa launch kedua | Akun runner/provider nyata; bukan pilot terintegrasi #132 |
| `recorded-runner` | Integrasi GitHub terekam dan runner sintetis #132, bagian dari #13 | CLI/fixture pilot existing: pin topology sampai request runner, reopen/replay satu acceptance, gagal preflight sebelum launch | Handshake live, credential asli, provider sandbox dan izin/scope rilis |
| `project-restore` | Restore graph #100, project+quota #130 | Restore SQLite disposable, scope/reopen/receipt/quota/provenance dan replay aman | Restore lingkungan nyata dan bukti operator #12/#53 |
| `config-restart` | Config durable, rollback scoped dan switch referensi dummy #8/#135/#151 | Test aplikasi reopen, CLI config rehearsal, pointer CAS, audit, scope, dan cek referensi individual dari revisi aktif | Aktivasi konfigurasi produksi, referensi/secret nyata, pemulihan staging dan sign-off #12 |
| `operator-readiness` | Dry-run #110, readiness #12/#53, katalog #31 dan observability #33 | CLI operator disposable HOLD, scope-query/failure, katalog/trace/projection fixture | Rehearsal staging, SLO, rotasi key, informasi observability nyata dan sign-off |

#130 tersedia setelah [CI exact main 1911a09](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50864627392);
wrapper hanya memakai tes existing. Pilot gabungan #132 diikutkan setelah
[CI exact main 8f4de21](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50865674448)
hijau; runner standalone dan GitHub recorded terpisah tidak dihitung sebagai
bukti gabungan. Config durable #135 dicakup setelah [CI exact main 77fbc33](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50866772338)
memverifikasi CLI dan test reopen/CAS existing. Provider live #13 tetap pending. Workflow [Owner feature test pack](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/owner-feature-pack.yml)
menyimpan `mandor-owner-feature-pack-*`: arsip laporan JSON penuh dan
contoh pilihan satu grup, **bukan ZIP preview yang bisa dijalankan**.
Unduhan CI dapat kedaluwarsa; jika tidak tersedia, jalankan perintah di atas
untuk menghasilkan laporan baru. Tidak ada kredensial, raw log, atau artefak
produksi di paket laporan.

## Opsi: ukur contention lokal saja

Grup `queue` menjalankan satu tes bernama
`test_short_ci_entrypoint_reports_real_separate_writers_and_recovery` dari
#139. Untuk melihat langsung laporan agregat dari perintah yang sama,
setelah setup Python, jalankan:

```sh
uv run --locked python -m mandor_lab.sqlite_contention --ci
```

[Lihat panduan driver #139](../operations/sqlite-concurrent-writers.md) dan
[workflow Concurrent SQLite writer fixture](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/sqlite-concurrent-writers.yml).
Mode ini memakai database SQLite sekali pakai dan batas total 10 detik;
mode fixture lain dibatasi maksimal 20 detik. Ini bukan pengukuran staging
5 menit per window, bukan pilot, dan tidak memberi otorisasi.

## Prasyarat yang tidak dapat digantikan

Untuk memisahkan keputusan rehearsal provider-disabled, izin pilot sandbox,
dan promosi, gunakan [kartu keputusan operator](../operations/operator-rehearsal-decision-card.md).

| Gate | Status di laporan ini |
| --- | --- |
| #12/#53 staging | **Pending**: target staging terotorisasi, runtime/commit yang dicatat, rehearsal backup/restore dan rotasi referensi, contention/SLO/retention dengan evidence, dan sign-off operator. |
| #13 provider nyata | **Pending**: sandbox dan provider yang dipilih pemilik, akses sandbox berizin dan tersimpan di tempat yang benar, gate #12 dan uji/pilot nyata terpisah. Jangan masukkan credential ke fixture. |
| #27/#28/#29/#30/#32/#34 rollout | **Pending**: bukti nyata, review/rollback dan persetujuan terpisah. Paket ini tidak memberi izin merge/publish/deploy dan tidak mengubah release gate. |

Lihat [roadmap #2](https://github.com/yuyun-codeup/mandor-staging/issues/2)
untuk cakupan keseluruhan. Paket menguji bagian sintetis yang sudah memiliki
jalur executable; bukan klaim semua issue #2 selesai.
