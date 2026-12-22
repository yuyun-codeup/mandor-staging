# Rehearsal SQLite dan artefak dari snapshot yang sama

[Issue #149](https://github.com/yuyun-codeup/mandor-staging/issues/149) memberi bukti **fixture lokal** untuk sebagian SR-011. Ini melengkapi [backup-only #110](operator-fixture-dry-run.md), [restore graf/accounting #130](project-quota-restore-fixture.md), dan [restore batch artefak #115](artifact-batch-fixture.md). Uji di sini mengikat file SQLite dan byte artefak, bukan menjalankan ketiga uji lama secara terpisah lalu menyimpulkan keterkaitannya.

Dari root checkout bersih, jalankan perintah operator yang sama dengan workflow **Operator fixture dry-run**:

```sh
python -m pip install -e '.[dev]'
python tools/operator_dry_run.py --commit-sha "$(git rev-parse HEAD)" --run-id 1 --run-attempt 1
pytest tests/test_snapshot_artifact_restore.py tests/test_operator_dry_run.py
```

Baca `checks.linked_snapshot_restore` dalam `operator-fixture.json`. Pada contoh berhasil, ada 2 referensi artefak (54 byte yang benar-benar dibaca kembali), 2 audit record, dan 2 event outbox pending terverifikasi. Status keseluruhan selalu **HOLD**, termasuk bila fixture lulus. Workflow mengikat laporan agregat pada SHA checkout dan ID/attempt run masing-masing, bukan pada staging; ID 1 di atas hanya contoh lokal.

## Yang diperiksa

1. Sebelum restore, pembuat fixture memegang dua checksum terpisah: SHA-256 dari backup SQLite dan SHA-256 dari manifest artefak. Manifest itu sendiri merujuk SHA snapshot, scope proyek, referensi yang wajib berisi konten, serta fingerprint audit/outbox. Tidak mengambil checksum pembanding dari input restore. Checksum fixture bukan tanda tangan atau otorisasi data dari pihak luar.
2. Backup harus mempunyai SHA tepat, bukan hanya lolos `integrity_check` atau mempunyai skema dan jumlah row yang sama. Restore memakai helper yang ada, ke file baru dalam direktori disposable. Setelah koneksi restore ditutup, hasil dibuka read-only untuk memeriksa integritas, skema, referensi artefak, audit dan outbox pada proyek yang diikat. Snapshot fixture fisik turut memuat proyek tetangga untuk menguji batas; proyeksi dan pemulihan byte hanya untuk proyek yang diikat.
3. ID, digest, ukuran, media/backend dan URI artefak dari baris SQLite harus tepat cocok dengan manifest. Artefak wajib dibaca dari CAS proyek, ditulis ke CAS disposable baru, lalu dibaca kembali dari salinan baru dengan verifikasi digest dan ukuran. Sidecar metadata atau receipt tulis saja tidak cukup.
4. Audit/outbox dibandingkan sebagai record, bukan sekadar jumlah. Payload fixture harus terikat ke ID dan digest yang sama. Outbox masih pending tanpa attempts atau delivery; **tidak** ada replay, dispatch, publish, atau pemeriksaan ref SCM. Cadangan dan artefak sumber tidak ditulis ulang.

Jika snapshot lain valid, checksum/link salah, scope tidak cocok, audit/outbox tidak cocok, atau byte hilang/rusak/metadata-only, cek gagal tertutup dengan kode singkat. Tidak ada ID proyek, digest konten, row mentah, path, atau payload di laporan. Direktori input/output dibuat oleh harness dan selalu disposable; CLI tidak menerima path atau backup eksternal.

**Batas:** Ini bukan format backup produksi, tidak menguji RTO, restore in-place, rotasi key, rekonsiliasi provider, atau otorisasi replay/publish. #12/#53 tetap memerlukan rehearsal dan bukti operator berwenang dari staging secara terpisah.
