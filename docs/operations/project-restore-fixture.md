# Rehearsal restore graf proyek sintetis

**Batas:** ini memulihkan graf task/run/step sintetis ke SQLite baru di memori, bukan backup operasional. Tidak membaca file atau kredensial, tidak menghubungi provider, dan tidak membuat bukti staging untuk #12 atau rollout #28.

Dari checkout yang sudah terpasang (`python -m pip install -e '.[dev]'`):

```sh
python -m mandor_lab.storage.project_restore
pytest tests/test_project_restore.py tests/test_project_restore_plan.py
```

Perintah pertama membuat sumber dan tujuan terpisah, membandingkan isi graf sesudah restore, lalu menutup keduanya. Keluaran sukses adalah JSON agregat: `evidence: "synthetic-only"`, `roundtrip: true`, `tasks: 1`, `runs: 1`, `steps: 1`. Perintah tidak memerlukan atau menggunakan database/operator nyata.

Untuk rehearsal yang juga memulihkan kuota dan receipt setelah restart, gunakan [restore graf dan accounting fixture #130](project-quota-restore-fixture.md). Jalur graf in-memory di halaman ini tetap sama.

## Kontrak manifest v1

`export_fixture_graph(connection, *, bound_project, requested_project)` dipanggil dalam transaksi sumber milik pemanggil. Preflight #97 memeriksa sumber disposable dan hubungan parent dalam snapshot yang sama. Masukan hanya fixture tepercaya; ID proyek, task, run dan step memakai pola `fixture-<jenis>-<1 sampai 9 digit ASCII>`. API menolak database berbasis file, schema tambahan, dan scope yang tidak cocok.

Objek JSON memuat **hanya** `schema: "mandor.fixture-project-graph"`, `schema_version: 1`, `project_id`, serta tiga daftar berikut. Batasnya 1.000 baris per daftar; daftar kosong valid dan data berlebih ditolak tanpa pemangkasan.

| Daftar | Field setiap baris |
| --- | --- |
| tasks | project_id, task_id, state, version |
| runs | project_id, run_id, task_id, state, version |
| steps | project_id, step_id, run_id, state, version |

State harus sah menurut domain; version adalah bilangan bulat positif SQLite. ID baris unik per daftar. Parent wajib ada di proyek yang sama. Nama, judul, konfigurasi workflow/engine, role, kind dan waktu sumber tidak disalin. Tujuan memakai nilai pengganti sintetis untuk kolom wajib di luar cakupan. Tidak ada attempt, job, artifact, audit, outbox, atau payload bebas di manifest ini.

`with restore_fixture_graph(manifest, bound_project=...) as destination:` membuat database `:memory:` sendiri, tanpa argumen path/tujuan. Validasi manifest selesai sebelum alokasi; penulisan graf dan ekspor pembanding dilakukan dalam satu transaksi. Bila verifikasi gagal, transaksi dibatalkan dan tujuan tidak diserahkan. Jika sukses, graf dapat diperiksa selama blok konteks; setelahnya database ditutup. Urutan daftar masukan tidak penting; ekspor diurutkan berdasarkan ID. CI menjalankan entry point yang sama serta uji isolasi, roundtrip, scope, rollback, dan input tak valid.
