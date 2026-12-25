# Paket uji fitur pemilik Mandor (#134)

Jalankan **19 grup** pada checkout bersih: 13 grup fixture baseline dan 5 grup baru untuk #163–#168, bukan uji provider nyata atau
persetujuan rilis. Untuk membuka dashboard interaktif tanpa menjalankan
seluruh paket tes, ikuti [panduan preview ReUI pemilik](../owner-preview.md). Paket memakai kembali perintah pemilik dan tes fitur yang sudah ada, bukan menggantinya dengan mock baru. Gunakan checkout bersih, Python 3.11, dan uv versi yang dipin di `pyproject.toml`.
Paket dijalankan pada host **POSIX** (Linux/macOS), bukan Windows native.
Untuk paket lengkap, siapkan Git, Node **24** dan Chromium Playwright.
CI membuktikan jalur berikut pada Ubuntu; Windows native tidak diuji dan ditolak.

```sh
uv sync --locked --python 3.11 --group browser
uv run --locked --group browser python -m playwright install chromium
uv run --locked --group browser python tools/run_owner_feature_tests.py --report ../mandor-feature-report.json --evidence-dir ../mandor-owner-evidence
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
`run_id` lokal, SHA lengkap commit, jumlah kasus dan status tiap grup. Di CI,
`github_run_id` dan `github_run_attempt` mengacu ke job checkout exact head PR
atau SHA push main; dua eksekusi paket dalam job yang sama memiliki `run_id`
lokal berbeda. Di luar Actions kedua kolom GitHub bernilai null.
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
database, bundle dan data kerja sementara dibersihkan ketika komando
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
| `mandor-distribution` | Nama CLI/modul/wheel #163, plugin #164, Orca #166, Specify #167 | Checkout bersih dengan `uv run --locked mandor`; wheel yang sama dari folder kosong melalui `uvx --offline --from <wheel> mandor`: smoke SQLite, lifecycle plugin, Orca demo sintetis, Specify CLI (pause/approve/reject dan reopen). Receipt berisi nama wheel dan SHA-256 | Instalasi dari registry publik, aset browser dalam wheel, atau rilis publik |
| `plugin-lifecycle` | Registry #164 | CLI katalog/install/enable/use/pin/rollback/disable/uninstall, audit persisten scoped dan rollback transaksi saat audit gagal | Mengunduh/mengeksekusi kode plugin sembarang atau akun live |
| `local-operator-desk` | Dashboard ReUI proyek #165 | Chromium lewat launcher loopback pada snapshot SQLite tertutup/tersegel: operator melihat detail, worker ditolak tanpa DOM berisi data; registry plugin terpasang; empat screenshot terikat SHA. Tes gabungan juga menghubungkan snapshot core + registry + run Specify yang terjeda, cek enam status langkah untuk run/proyek cocok, tolak binding nonaktif dan proyek lain tanpa raw ID/prompt | Database live, akses perangkat fisik, persetujuan produksi; UI dijalankan dari **checkout**, bukan aset wheel |
| `orca-recorded` | Plugin Orca #166 | CLI sintetis dan impor snapshot terekam berlingkup, penolakan symlink, proyeksi tanpa path/nama asli | Bukan sesi desktop Orca asli, proses Codex, shell, provider atau terminal remote |
| `specify-workflow` | Specify / GitHub Spec Kit #167 | Fixture SDD upstream tak diubah, import/export kanonik, run disematkan ke fingerprint/config, gate pause/resume setelah reopen, replay dan keputusan bersamaan | Empat fase **simulasi** dan dua keputusan manusia fiktif, bukan agent yang mengeksekusi langkah. Validator Python upstream terpin diuji dalam workflow Specify terpisah, bukan klaim menjalankan workflow upstream |
| `integrated-wave` | Integrasi lintas #28/#29/#30/#32/#34 dan #188 | Satu matrix menguji durable project scope, topology/UNKNOWN, policy HOLD, object retention/hold, queue backpressure, scale HOLD/continue, serta batas publish | Semua hasil tetap synthetic-only; staging, provider, desktop Orca, publish, deploy, dan release sign-off tetap pending |

Lima grup baru menjalankan node pytest dengan nama tetap: parameter yang
ada ikut dihitung, tetapi file penuh tidak diulang. Nama node muncul dalam
`named_witnesses` jika validasi JUnit berhasil. Jalankan satu contoh tanpa
browser: `uv run --locked python tools/run_owner_feature_tests.py --feature orca-recorded`.
Contoh `queue` sendiri: 1 lulus/18 tidak dipilih (**bukan** 19 lulus);
paket lengkap harus 19 lulus/0 dilewati. Berapa pun hasilnya, status tetap
`HOLD`, tanpa izin merge/publish atau kontak provider.

Opsi `--evidence-dir` menerima direktori **baru di luar checkout**. Jika
dipakai saat `local-operator-desk` dipilih, folder `local-operator-desk/`
berisi manifest dan empat PNG terverifikasi: overview auditor 1366×900,
detail attempt operator 820×1180, audit ditolak untuk worker 390×844, dan
navigasi keyboard worker 320×800. Laporan memuat viewport, role, SHA-256 PNG,
SHA kode, dan identitas run CI. Gambar adalah hasil browser lokal pada data
sintetis tersimpan, bukan screenshot staging. Grup distribusi membangun wheel
tepat satu kali untuk kedua checker. Instalasi dependensi build (uv/npm) dapat
mengakses registry; skenario Mandor yang diuji hanya fixture/loopback/offline.

### Bukti komponen sebelum integrasi #168

Run berikut memverifikasi **komponen pada commit masing-masing**, bukan hasil
paket 18 grup. Untuk hasil gabungan gunakan SHA, run/attempt dan artefak
dari workflow **Owner feature test pack** yang sedang Anda periksa.

| Komponen | Run push/main yang dijalankan |
| --- | --- |
| Nama tunggal `mandor` #163 | [Distribusi b9db6159, run 51045901268](https://github.com/yuyun-codeup/mandor-staging/actions/runs/51045901268) |
| Plugin #164 | [Distribusi ce0d5ac2, run 51047207972](https://github.com/yuyun-codeup/mandor-staging/actions/runs/51047207972) |
| Orca #166 | [Checkout/wheel ffa09886, run 51048083772](https://github.com/yuyun-codeup/mandor-staging/actions/runs/51048083772) |
| ReUI #165 | [Desk ed4cb7b5, run 51049151423](https://github.com/yuyun-codeup/mandor-staging/actions/runs/51049151423); zip visual `local-operator-desk-51049151423-1` terpisah dari bundel aset operator |
| Specify #167 | [Validator upstream + checkout/wheel 6f51fa97, run 51049868609](https://github.com/yuyun-codeup/mandor-staging/actions/runs/51049868609): artefak memisahkan validasi skema upstream (0 langkah dieksekusi) dari simulasi Mandor |

#130 tersedia setelah [CI exact main 1911a09](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50864627392);
wrapper hanya memakai tes existing. Pilot gabungan #132 diikutkan setelah
[CI exact main 8f4de21](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50865674448)
hijau; runner standalone dan GitHub recorded terpisah tidak dihitung sebagai
bukti gabungan. Config durable #135 dicakup setelah [CI exact main 77fbc33](https://github.com/yuyun-codeup/mandor-staging/actions/runs/50866772338)
memverifikasi CLI dan test reopen/CAS existing. Provider live #13 tetap pending. Workflow [Owner feature test pack](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/owner-feature-pack.yml)
menyimpan `mandor-owner-feature-pack-*`: arsip laporan JSON penuh, manifest/PNG, dan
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
uv run --locked python -m mandor.sqlite_contention --ci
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
| #166 desktop Orca | **Pending**: sesi dan data workspace asli tidak dibuka oleh paket. `demo` dan snapshot fixture tidak membuktikan perilaku desktop pengguna. |
| #13 provider nyata | **Pending**: sandbox dan provider yang dipilih pemilik, akses sandbox berizin dan tersimpan di tempat yang benar, gate #12 dan uji/pilot nyata terpisah. Jangan masukkan credential ke fixture. |
| #27/#28/#29/#30/#32/#34 rollout | **Pending**: bukti nyata, review/rollback dan persetujuan terpisah. Paket ini tidak memberi izin merge/publish/deploy dan tidak mengubah release gate. |

Lihat [roadmap #2](https://github.com/yuyun-codeup/mandor-staging/issues/2)
untuk cakupan keseluruhan. Paket menguji bagian sintetis yang sudah memiliki
jalur executable; bukan klaim semua issue #2 selesai.


## Visual proof for the joined Specify desk

The `local-operator-desk` artifact also contains `joined-specify/manifest.json`.
Its Chromium evidence uses the canonical three-store fixture (core, enabled plugin
registry, and Specify workflow state) through the same loopback ReUI launcher as
the operator. The enabled control shows all six persisted Specify steps, while a
disabled binding and a foreign project are denied before any step data is shown.
This is synthetic, local-only evidence: it does not certify a staging provider,
production readiness, publish, or release.
