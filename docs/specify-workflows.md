# Workflow Specify di Mandor

Mandor membaca definisi Spec Kit **sebagai data**, bukan mengeksekusi agen coding. Integrasi ini meneruskan katalog #31: API lama untuk metadata/katalog tetap kompatibel, sedangkan plugin `specify` menambahkan impor nyata dan riwayat langkah lokal. Hasil `SIMULATED` tidak berarti spesifikasi, rencana atau kode betulan sudah dibuat. Tidak ada provider, credential, publish, deployment, atau keputusan rilis.

## Mulai dari fixture resmi

Dari checkout:

~~~sh
uv sync --locked
uv run --locked mandor specify demo --verdict pause < tests/fixtures/specify/workflow.yml
uv run --locked mandor specify demo --verdict approve < tests/fixtures/specify/workflow.yml
uv run --locked mandor specify demo --verdict reject < tests/fixtures/specify/workflow.yml
~~~

Tes pertama berhenti di `review-spec`. Tes kedua menyimulasikan dua keputusan berbeda (`review-spec`, `review-plan`) oleh identitas reviewer **fiktif**; empat fase tercatat, tanpa menjalankan CLI/agen. Tes ketiga menolak gate pertama dan menandai langkah tersisa `NOT_RUN`. Demo membuat database plugin dan preview dalam direktori sementara, lalu membersihkannya. Tanpa `--verdict`, perilaku baku adalah **pause**, bukan approve. Ketiganya menghasilkan `HOLD`, `publish_authorized: false`.

Wheel yang sudah dibangun tidak memerlukan checkout, dependency YAML atau instalasi Specify. Gunakan path wheel absolut dan simpan fixture input di lokasi pilihan:

~~~sh
uvx --offline --from /path/to/mandor-VERSION-py3-none-any.whl mandor specify demo --verdict pause < workflow.yml
~~~

## Proyek dan state yang disimpan

Simpan dua berkas SQLite terpisah dalam direktori lokal milik operator. Jangan pilih DB aplikasi, file staging, file milik orang lain, atau direktori yang dapat ditulis pengguna lain. Tidak ada registry jarak jauh, discovery Python, atau instalasi paket.

~~~sh
uv run --locked mandor plugins --db plugins.sqlite --project demo install specify
uv run --locked mandor plugins --db plugins.sqlite --project demo enable specify --expected 1
uv run --locked mandor specify inspect --registry plugins.sqlite --project demo < workflow.yml
uv run --locked mandor specify export --registry plugins.sqlite --project demo < workflow.yml > workflow.json
uv run --locked mandor specify start --registry plugins.sqlite --project demo --state preview.sqlite --run run-one --config fixture-v1 < workflow.json
uv run --locked mandor specify status --registry plugins.sqlite --project demo --state preview.sqlite --run run-one
~~~

`--config` adalah referensi konfigurasi **fixture** yang diberikan host, bukan bukti suatu konfigurasi produksi aktif. Kapabilitas `preview`, peran, dan scope proyek diperiksa **sebelum** membaca stdin. `inspect` hanya memproyeksikan metadata aman; `export` sengaja mengeluarkan dokumen authoring tervalidasi dalam JSON kanonik (jangan masukkan rahasia). Tidak ada evaluasi ekspresi atau pengambilan source dari URL/path di manifest. Local CLI tidak menyediakan bendera untuk menyamar sebagai reviewer.

Host yang sudah mengautentikasi operator/reviewer memakai `mandor.specify.runtime.SpecifyWorkflows(path, registry=registry, access=controller)` sebagai context manager. Dengan `PluginPrincipal` yang dibuat oleh **host**, bukan request/manifest:

~~~python
with SpecifyWorkflows(preview_db, registry=plugins, access=access) as workflows:
    paused = workflows.start(operator, project_id, run_id,
                             config_revision_id="fixture-v1", read=trusted_fixture.read_bytes)
    next_status = workflows.review(
        reviewer, project_id, run_id, gate_id=paused["current_step"],
        expected_revision=paused["revision"], fingerprint=paused["fingerprint"],
        verdict="approve", request_key="review-spec-01",
    )
~~~

Reviewer harus berhak `review` pada proyek yang sama dan bukan aktor yang memulai run. Gate apa pun hanya memutuskan simulasi tersebut, bukan publish. Membaca state tidak memerlukan hak review: `SpecifyWorkflows(path, registry=registry, access=access, read_only=True).status(principal, project_id, run_id)` lewat context manager. Ini adalah model baca untuk dashboard: beri ID run yang diikat **secara eksplisit** oleh host, jangan mencocokkan nama atau membuat data live. Kegagalan binding/capability/scope hilangkan data; jangan fallback ke aktor berhak lebih. Status berisi ID, versi, fingerprint, revisi plugin/konfigurasi/run, langkah aktif, dependensi dan status langkah; tidak berisi prompt, backend token, raw output atau pilihan default dari manifest.

## Kontrak format dan langkah

Acuan: [workflow resmi pada commit `76b80b5`](https://github.com/github/spec-kit/blob/76b80b5f439b7413978c2b28c752a09f92918b3e/workflows/speckit/workflow.yml), [validator upstream](https://github.com/github/spec-kit/blob/76b80b5f439b7413978c2b28c752a09f92918b3e/src/specify_cli/workflows/engine.py), [jenis langkah](https://github.github.com/spec-kit/workflow-steps/types.html). Distribusi `specify-cli` **1.5.1**, schema **"1.0"**, contoh SDD **1.0.2**. Mandor menerima subset yang disebut di sini, **bukan** seluruh bahasa upstream.

| Input | Arti di Mandor |
|---|---|
| `command` eksplisit atau default; persis `speckit.specify`, `.plan`, `.tasks`, `.implement` | Catat fase bertipe `phase / SIMULATED`. Tidak melakukan dispatch ke Specify, shell ataupun agent. |
| `type: gate` | Pause; hanya keputusan host untuk gate/revisi/fingerprint spesifik yang dapat melanjutkan atau menolak. Hanya approve/reject dan abort-on-reject. |
| `type: slot` dengan nama literal | Slot tak terisi dicatat `SKIPPED`. Overlay tidak didukung. |
| **Ekstensi Mandor** `type: mandor-check` | Hanya `check: fixture-ok` → `PASSED`, atau `fixture-denied` → `FAILED`. Bukan upstream custom step yang diinstal. |
| **Ekstensi Mandor** `x_mandor_needs` | Daftar ID unik dari langkah sebelumnya; tanpa field ini, dependensi langsung adalah langkah sebelumnya. Urutan eksekusi serial, tidak ada resolusi dinamis. |

Integrasi/template args pada fixture resmi (`{{ inputs.integration }}`, `{{ inputs.spec }}`) adalah literal yang dikenali, **tidak diinterpolasi**. Blok `requires` bersifat informasional. Deklarasi input string terikat, input verdict tidak boleh memiliki default nonkosong atau dipersyaratkan. Tidak ada impor executable: `shell`, `prompt`, command lainnya, `init`, `github`, kontrol alur, include/nested workflow, overlay, langkah custom, fungsi/transform ekspresi, path atau runtime tidak dikenal **ditolak untuk seluruh dokumen**. Mandor tidak memanggil `specify workflow add/run/resume`; tidak ada perintah upstream `workflow validate` yang diandalkan. 

JSON dan subset YAML menerima satu mapping; key unik; maksimum 32 KiB baik untuk input UTF-8 maupun ekspor kanonik (agar hasil ekspor selalu dapat diimpor ulang), 512 node, 12 tingkat, 32 langkah. YAML memakai indentasi 2 spasi, mapping/list sederhana, string berpetik tunggal/ganda, bool literal, dan daftar inline scalar seperti `[approve, reject]`. Kutip versi dan literal ambigu. Komentar satu baris penuh diterima. Tidak mendukung block scalar, inline comment/inline map, beberapa dokumen, tags/aliases/anchors/merge, ekspansi environment, duplicate/cycle. Gunakan JSON kanonik untuk interop. Perubahan whitespace atau komentar saja tidak mengubah fingerprint; perubahan authoring dengan ID/versi yang sama ditolak pada proyek tersebut.

SQLite menyimpan rencana bertipe dan hash penuh (bukan teks prompt), binding proyek/run/config/plugin, status dan receipt keputusan atomik. Percobaan dengan request key dan payload yang persis sama mengembalikan respons pertama tanpa mengulang langkah; key dengan payload berbeda, revisi/gate/fingerprint lama, target lintas proyek, atau binding plugin yang diubah ditolak. Start ulang dengan pin yang sama mengembalikan posisi terakhir. Uninstall/disable tidak memberi izin historis; jangan menandai fixture sebagai bukti sign-off nyata.

## Bukti yang dapat diulang

- `tests/test_specify_definition.py`: digest file utuh, YAML/JSON roundtrip, batas parser, deklarasi yang ditolak.
- `tests/test_specify_runtime.py`: dua gate, dua koneksi, restart, replay, kontrol peran, sumber tak dibaca saat ditolak, rekaman sebab gagal dan penolakan.
- Workflow Actions **Specify workflow compatibility and owner fixture** menguji checkout dan `uvx --offline --from <wheel>` dari direktori kosong. Sebuah proses verifikasi development terpisah membaca fixture upstream persis dan ekspor JSON memakai `WorkflowDefinition.from_string` + `validate_workflow` dari commit upstream yang dipin. Tidak mengirim manifest pengguna ke runtime upstream, tidak mengeksekusi langkah, tidak memasang dependency upstream di wheel Mandor. Artefak Actions `mandor-specify-fixture-<run>-<attempt>` menyimpan tiga JSON agregat: pemilik/CLI dan digest wheel (`owner.json`), validasi terpin (`upstream.json`), serta SHA checkout aktual dan run/attempt (`provenance.json`).
- Fixture vendored: [sumber dan lisensi MIT](../tests/fixtures/specify/LICENSE). SHA-256 berkas asli `dc0409237d62f267b2d496022cbafadb1fcebe2c1335127fead51dbcd5acbd84`; hash dokumen kanonik Mandor berbeda karena serialisasi JSON.

## Uji sendiri: validator resmi terpasang dan bukti file per fase

`mandor specify validate-upstream` bukan perintah upstream yang dibuat-buat. Mandor mengimpor dokumen sebagai data, memeriksa kapabilitas plugin, dan hanya mengirim **ekspor kanonik dengan digest tetap** dari workflow resmi terpin ke parser + validator Python milik Specify 1.5.1. Dokumen pengguna yang berbeda masih bisa di-`inspect`/di-`export` dan dicatat, tetapi tidak diberikan ke runtime upstream. Validasi ini tidak menjalankan langkah. Gunakan lingkungan terpercaya; instalasi dependency memerlukan jaringan sekali dan terpisah dari pemeriksaan:

~~~sh
wheel=/absolute/path/to/mandor-0.1.0-py3-none-any.whl
spec='specify-cli @ git+https://github.com/github/spec-kit.git@76b80b5f439b7413978c2b28c752a09f92918b3e'
uvx --from "$wheel" --with "$spec" mandor specify validate-upstream \
  --registry "$pilot/plugins.sqlite" --project demo < workflow.yml
~~~

Gunakan fixture resmi pada pin di atas atau ekspor kanonik dari fixture itu. Registry plugin `specify` harus sudah di-install dan di-enable seperti contoh sebelumnya. Distribusi tanpa pin VCS, versi berbeda, atau pemasangan rusak ditolak; tidak ada fallback ke demo.

`checkpoint` mencatat **file kerja nyata yang sudah dibuat operator**, bukan menjalankan fase ataupun menyetujui gate. Gunakan satu direktori baru mode 0700 per proyek/run, dengan parent tepercaya; jangan masukkan secret, laporan internal, atau direktori yang bisa dimodifikasi pihak lain. Contoh dari checkout, dengan variabel `pilot` ke direktori privat, workflow yang sudah diperiksa, dan file spesifikasi lokal yang benar-benar ingin dicatat:

~~~sh
mkdir -m 700 "$pilot/receipts"
uv run --locked mandor specify checkpoint --registry "$pilot/plugins.sqlite" \
  --project demo --run owner-run --ledger "$pilot/receipts" --step specify \
  --artifact "$pilot/spec.md" < workflow.yml
uv run --locked mandor specify checkpoints --registry "$pilot/plugins.sqlite" \
  --project demo --run owner-run --ledger "$pilot/receipts" < workflow.yml
~~~

Lanjutkan ke `plan`, `tasks` dan `implement` dengan file hasil yang sesuai setelah pekerjaan dilakukan operator. `next_phase` hanya fase yang belum memiliki tanda terima, **bukan izin melewati human gate**. Setiap tanda terima dipin ke proyek, run, fingerprint workflow, revisi plugin, id fase, ukuran dan SHA-256; tidak menyimpan isi atau path file. Mengulang `checkpoint` dengan bytes yang sama memeriksa kecocokan tanpa menimpa apa pun; file berubah, urutan salah, plugin dinonaktifkan, binding berubah atau proyek lain ditolak. Mulai run/ledger baru bila revisi yang diperiksa berubah. Pembacaan `checkpoints` menampilkan catatan lokal, bukan autentikasi siapa pembuat file atau bukti status di staging.

Untuk Orca, gunakan [panduan pembacaan desktop asli dan snapshot](integrations/orca.md). `orca status --allow-local-read` hanya memeriksa status/registrasi pada desktop uji yang **sudah hidup**; daftar worktree berasal dari rekaman operator, bukan akses desktop langsung. Tidak perlu memulai sesi Orca untuk memvalidasi workflow Specify.
