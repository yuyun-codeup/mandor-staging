# Mandor operator dashboard · ReUI (#27)

Untuk launcher dengan pemeriksaan manifest atau ZIP preview CI, gunakan
[panduan preview ReUI pemilik](../../../docs/owner-preview.md). Langkah
build langsung di bawah ini juga membuka dashboard Mandor dengan data
sintetis, tanpa rollout atau koneksi provider. Dari root repo, siapkan
Python 3.11+ dan Node 24:

```bash
python -m pip install -e .
python tools/dashboard_operator_fixture.py > ui/dashboard/reui-preview/src/operator-fixture.generated.json
cd ui/dashboard/reui-preview
npm ci --ignore-scripts
npm run typecheck
npm run build
python -m http.server 8100 --bind 127.0.0.1 --directory dist
```

Buka `http://127.0.0.1:8100/`. Tidak ada CDN, koneksi provider, kredensial,
telemetri, operasi tulis, endpoint live, atau permintaan data saat runtime.
Pemasangan dependensi untuk build terpisah dari runtime dashboard.

## Cakupan dan kriteria penerimaan

| Bagian | Sumber baca dan perilaku | Bukti |
| --- | --- | --- |
| Overview | Proyek, jobs, runs, attempts dan dead letters SQLite; health dan p95/budget dari observasi sintetis dalam audit timeline. Meter memakai angka dari snapshot, bukan angka hardcode di UI. | Chromium memeriksa latency, antrian, UNKNOWN; pytest memeriksa hasil query. |
| Task/run/attempt | Task dan state, step, attempt, lease/fence generation, catatan recovery, timeline dari event, korelasi/kausasi bila tersedia. UNKNOWN pada attempt tidak mengubah state run. | Keyboard memilih run; Chromium memeriksa stale lease, transisi, korelasi/kausasi dan recovery. |
| Review/publish | Gate dan role yang dibutuhkan, keputusan review, status evidence yang diperlukan, reviewed head, target head tercatat, drift dari catatan recovery, emergency brake dari observasi sintetis. | Chromium memeriksa human gate, drift, restricted evidence, emergency brake, dan aksi nonaktif. |
| Audit/outbox/dead letters | Audit berdasarkan project/role; kontrol filter aksi atau correlation ID, urutan waktu, paginasi 3 baris pada snapshot terbatas. Outbox memuat attempt count; dead-letter memakai alasan yang disanitasi. | Pytest menolak role override/scope lain; Chromium menguji keyboard, filter, sort, paginasi, dan worker yang tidak berhak melihat audit. |
| Semua view | Ready, incident, stale, loading, empty, error, permission denied dan degraded/offline. Status jelas dibedakan dari data; denied/error/loading tidak menampilkan baris lama. | Chromium benar-benar merender keempat view pada 1366×900, 820×1180 dan 390×844; 96 PNG + manifest. |
| ReUI, aksesibilitas dan isolasi | Badge dan Alert asli (lisensi MIT ada di build); tokens bersama, fokus terlihat, tabel semantik, struktur heading, label, status ARIA dan reduced motion. | Chromium menguji all primary flows, urutan keyboard, outline, kontras teks panel, tanpa overflow atau request data/pihak luar. |

Generator mengisi SQLite **in-memory** dari data sintetis, memindahkan koneksi
ke `query_only`, dan melalui `LocalTransport` + `ApplicationBoundary` meminta
proyeksi `operator_dashboard`. Project dan role dipasang oleh komposisi fixture
bukan diambil dari klaim query browser. Proyeksi menolak scope tak berizin dan
filter/paginasi browser dibatasi snapshot 64 maksimum per koleksi. Query
`audit_page` asli dan fixture preview sebelumnya tetap dapat diuji di
`/fixture-preview.html`.

## Visual review

Workflow [ReUI component preview QA](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/dashboard-reui-qa.yml)
menjalankan build dan merender entry point
utama dengan Chromium, serta mengunggah PNG per view/viewport/state di folder
`operator/`, bersama manifest SHA, browser, viewport, state dan deviasi.
Artefak visual CI dapat kedaluwarsa. Untuk membuat ulang secara lokal,
instal Playwright 1.56.0 serta paket Chromium, lalu jalankan:
`python tools/check_operator_dashboard.py --output /tmp/mandor-operator`.

Screenshot berasal dari render fixture, bukan desain statis atau evidence
staging. Integrasi provider, provisioning dan rollout menunggu #12. Tidak ada
parity auth live: pilihan role hanya simulasi atas fixture yang sudah difilter.
Artifact source, URI, digest, akses dan payload tidak diekspor; kebijakan artifact
nyata belum terekspos di query ini. Approve, publish, replay, retry dan reconcile
sengaja nonaktif. State health, SLO, drift dan brake dicatat di sumber sintetis,
bukan polling live. Pengujian Chromium viewport bukan klaim pengujian
perangkat fisik atau sertifikasi assistive technology. Tidak ada sign-off
produksi yang diasumsikan.

## Bukti keyboard 320 CSS px (#145)

Workflow visual yang sama mempertahankan matriks **96 screenshot** desktop,
tablet dan mobile. Ia menambahkan alur terpisah pada **320×800 CSS px**:
Tab, Shift+Tab, Enter dan navigasi native picker/filter tanpa memindahkan
fokus lewat script. Tes memeriksa fokus terlihat, reflow horizontal, lease
stale, publish brake dan audit Worker yang tidak lagi menampilkan data,
kontrol atau korelasi audit setelah pindah dari role yang punya akses. Aksi
recovery/publish tetap nonaktif. Ini pengujian tampilan fixture, bukan
mekanisme otorisasi browser live.

Pada [workflow ReUI](https://github.com/yuyun-codeup/mandor-staging/actions/workflows/dashboard-reui-qa.yml),
buka artifact dari run hijau yang relevan lalu lihat
`operator/keyboard-320/index.md` atau `index.json`. Indeks memuat SHA
checkout, Chromium, viewport, dan empat PNG: overview ready, recovery-detail,
review brake, dan audit denied. Gunakan [panduan preview pemilik](../../../docs/owner-preview.md)
untuk menjalankan fixture di loopback; tidak ada preview publik live. Artefak
ini bukan uji perangkat fisik, sertifikasi aksesibilitas, atau bukti staging.

## Preview fixture #72 sebelumnya

`/fixture-preview.html` tetap tersedia sebagai preview terisolasi dan bukti
regresi #72. `ui/dashboard/index.html` juga tetap demo lama yang terpisah.

### Kontrak fixture audit v1


Snapshot dasar audit tercatat di `src/audit-fixture.v1.json`. Untuk
membandingkan dengan model kanonik, jalankan `python tools/dashboard_audit_fixture.py`
dari root repo setelah memasang paket lokal. Generator selalu memakai dua proyek
sintetis dalam SQLite in-memory; hanya ID audit, aksi, dan timestamp UTC dari
proyek terpilih yang masuk ke JSON. Actor dan payload tidak disalin. Tes pytest
membandingkan hasil generator dengan fixture yang dipakai Chromium. Bagian preview
lain masih memakai fixture tampilan sendiri; ini bukan koneksi backend atau staging.

Panel audit mengambil halaman dari `src/audit-pages.v1.json`. Untuk membuat
ulang katalog, jalankan `python tools/dashboard_audit_fixture.py --pages`.
Query `audit_page` memfilter **di SQLite** berdasarkan proyek dan aksi sebelum
membagi data menjadi halaman dua baris; urutan stabil memakai waktu dan ID. Perubahan filter atau state
mengatur ulang halaman. Paginasi hanya mencakup snapshot fixture yang tersedia,
bukan klaim paginasi database produksi. Saat akses ditolak, tabel dan kontrol
tidak dirender. CI Chromium memeriksa perpindahan halaman dan reset tersebut.

Generator audit mengisi basis data sementara, mengaktifkan mode baca-saja SQLite,
lalu meminta query `audit` lewat `LocalTransport` dan `ApplicationBoundary`.
Proyeksi hanya menerima baris audit proyek sintetis yang ditetapkan. Kegagalan
query atau scope yang tidak cocok menghentikan ekspor tanpa snapshot parsial.
Browser tetap memakai JSON saat build; tidak ada endpoint staging atau klaim
autentikasi produksi. Pilihan filter dan halaman dibatasi katalog hasil query tersebut.

## Daftar run dari query lokal

Panel **Project runs** memakai `src/runs.v1.json`. Jalankan
`python tools/dashboard_runs_fixture.py` untuk membuat ulang snapshot dari SQLite
in-memory. Generator hanya membaca `run_id`, `workflow_id`, dan `state` melalui
query `runs` setelah mengaktifkan mode baca-saja. Baris diurutkan menurut ID,
bukan waktu. Query yang gagal, salah proyek, atau melebihi batas 16 run ditolak.
Status run bersumber dari enum run; insiden pada attempt tidak mengubah status
run menjadi UNKNOWN. Waktu mulai, ID attempt, dan relasi task di panel detail
adalah konteks sintetis UI terpisah, bukan keluaran query tersebut.

## Matriks penerimaan #72

| Kriteria | Bukti yang bisa diperiksa |
| --- | --- |
| Shell ReUI, ringkasan proyek/antrean/run, detail task/run | Build dari `index.html` direktori ini, Badge dan Alert MIT asli, token tema bersama, tabel semantik dan kontrol berlabel. |
| Query, filter, paginasi dan isolasi proyek | `audit_page` di application/read boundary; pytest membandingkan halaman aktual dari SQLite baca-saja dengan JSON yang dirender. Proyek kedua tidak ikut. Proyeksi jobs dan runs juga diperiksa terhadap query asli; metadata tampilan lainnya adalah fixture. |
| UNKNOWN, dead-letter dan stale | Pilih Dead-letter untuk hasil dispatch UNKNOWN (tidak sama dengan status run), jumlah antrean dan detail attempt; Stale menandai snapshot lama. Ready tidak menampilkan insiden palsu. |
| Loading, empty, error, denied, degraded/offline | Chromium memilih tiap state; pada denied serta state tanpa data tidak ada record atau kontrol proyek. |
| Keyboard, fokus, kontras, reduced motion | Chromium memeriksa fokus keyboard, disclosure dan filter, outline fokus, kontras teks pada panel/kontrol, dan mode reduced motion pada ukuran desktop/narrow. |
| Tanpa mutasi atau akses luar saat runtime | Hanya GET aset build melalui loopback. Tes melarang request data, mutasi, origin eksternal dan WebSocket. Tidak ada credential, CDN runtime atau provider. |
| Bukti visual dan reproduksibilitas | Job **ReUI component preview QA** membuka entry point build yang sama dan menyimpan 16 PNG (8 state × 2 viewport), manifest, serta SHA. CI utama menguji pytest dan Ruff. |

Batas verifikasi: ini membuktikan fitur operator **lokal dan read-only**.
Screenshot sintetis bukan bukti staging, aksesibilitas seluruh produk, maupun
sign-off. #27 dan #72 selesai untuk dashboard fixture. Gerbang #12/#53
dan rollout dashboard tetap terpisah.
