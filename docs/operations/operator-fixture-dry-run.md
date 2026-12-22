# Dry-run kesiapan operator

**Scope:** fixture lokal saja. Runbook ini mendukung [#12](https://github.com/yuyun-codeup/mandor-staging/issues/12) dan [#53](https://github.com/yuyun-codeup/mandor-staging/issues/53), tetapi **tidak** menutup keduanya, menghubungi provider, mengakses secret atau config staging, menjalankan eksperimen contention, atau mengotorisasi rilis.

## 1. Operator fixture dan CI

Dari root checkout bersih:

```sh
python -m pip install -e .
python tools/operator_dry_run.py --commit-sha "$(git rev-parse HEAD)" --run-id 1 --run-attempt 1
```

ID dan attempt `1` hanya contoh lokal. Gunakan mode lokal tanpa menentukan `--source`; jangan mengajukan catatan lokal ini sebagai run GitHub. Di Actions, workflow **Operator fixture dry-run** memakai SHA yang benar-benar di-checkout (ref gabungan untuk PR), run ID dan attempt dari job. Output satu file `operator-fixture.json` dalam artefak `operator-fixture-<run ID>-<attempt>`. Provenance ini mengikat laporan ke eksekusi yang menyusunnya, bukan attestation bahwa bukti sampel berasal dari run itu.

| Cek | Yang bekerja | Yang tidak dibuktikan |
| --- | --- | --- |
| Config, health, dan readiness | Aktifkan satu revisi config in-memory; jalankan query health, liveness dan readiness menggunakan boundary yang ada, dengan probe SQLite lokal dan sinyal readiness yang diinjeksi | Config deployment, health provider, kemampuan layanan nyata, ketersediaan key, atau kesiapan staging |
| Backup/restore SQLite | Backup dari sumber sintetis in-memory, pulihkan ke salinan baru di direktori sementara, periksa integritas/skema/count dan verifikasi digest; bersihkan salinan | Backup database aktif, pemulihan operasional, RTO/RPO, atau promosi data |
| Snapshot SQLite + bytes artefak [#149](linked-snapshot-restore-fixture.md) | Periksa checksum snapshot/manifest terpisah, reopen database hasil restore dan verifikasi referensi, audit, outbox serta byte yang dipulihkan pada scope yang sama | Tidak menjalankan replay/dispatch/publish atau membuktikan restore staging |
| Restore graf proyek [#100](project-restore-fixture.md) | Round-trip graf task/run/step dan bandingkan sumber sesudahnya | Blob artefak, data di luar graf, restore in-place |
| Paket bukti rilis [#101](release-fixture/README.md) | Periksa versi, kelas dan binding kandidat/SHA/run pada sampel sintetis yang ada | Asal bukti dari CI nyata, sign-off, publish, staging, atau pilot |
| Window SQLite [#102](sqlite-contention-evidence.md) | Pakai parser/evaluator #102 pada pasangan window contoh; simpan histori dan sinyal agregat saja | Tidak menjalankan harness contention dan tidak mengukur throughput/persentil di staging |

CLI tidak menerima path data atau database. Ini hanya memakai fixture yang dikomit di repo dan database/file yang dibuat sendiri. Manifest tidak menyalin metadata operator, nilai fixture, path database, atau exception. `fixture_status: "pass"` dan exit 0 berarti cek sintetis selesai. Bukti fixture hilang, cacat, salah kelas, atau histori terputus menghasilkan exit 1 dan alasan per cek; metadata CLI tidak valid menghasilkan exit 2 tanpa manifest. Manifest (baik exit 0 maupun 1) tetap memuat `decision: "HOLD"`, `staging_evidence: "not_evaluated"`, dan `publish_authorized: false`. Sinyal threshold dari window contoh bukan keputusan scale.

## 2. Operator staging (terpisah, tidak dijalankan CLI)

Operator yang berwenang mengunci kandidat dan jendela, memilih staging dan tujuan isolasi, lalu mengikuti [matriks rehearsal QA-2](../qa/qa2-regression-rehearsal.md). Rekam hasil nyata di catatan akses terbatas: backup/restore ke salinan terisolasi, pemeriksaan referensi rotasi tanpa nilai key, contention dan recovery, serta SLO/retention. Jangan unggah kredensial, tautan privat, rekaman operator, atau payload ke GitHub publik. Jika target tidak jelas, ada efek ganda, UNKNOWN belum direkonsiliasi, atau integritas tidak cocok, berhenti dan laporkan kondisi yang diamati.

## 3. Sign-off dan rollback (tetap manual)

Lengkapi [serah terima keputusan rilis](release-decision-record.md) bersama operator, pemilik keputusan dan reviewer independen. Pertahankan HOLD bila bukti atau persetujuan belum lengkap; keberhasilan CI bukan otorisasi. Bila staging harus dihentikan, bekukan klaim dan side effect baru, catat titik berhenti dan keadaan antrean/audit, lalu reviewer menilai rencana rollback yang kompatibel di [checklist produksi](../production-readiness.md). Jangan menimpa database aktif atau melakukan downgrade skema destruktif; lanjut hanya setelah verifikasi integritas, rekonsiliasi dan persetujuan baru.
