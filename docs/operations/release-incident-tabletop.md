# Tabletop insiden operator rilis (fixture)

Latihan ini mendukung [#36](https://github.com/yuyun-codeup/mandor-staging/issues/36) lewat [#125](https://github.com/yuyun-codeup/mandor-staging/issues/125). Ini berbeda dari [dry-run kesiapan umum](operator-fixture-dry-run.md): fokusnya keputusan saat ada insiden dan handoff, bukan health atau benchmark. Ini bukan rehearsal staging, tidak mengubah release/claim nyata, tidak menjalankan rollback produksi, dan tidak menyentuh jaringan, provider, kredensial, atau konfigurasi produksi.

## Jalankan dan periksa hasil

Dari root checkout bersih:

```sh
python -m pip install -e '.[dev]'
python -m mandor_lab.incident_tabletop < docs/operations/release-fixture/sample.json
pytest tests/test_incident_tabletop.py tests/test_release_evidence.py
```

Gunakan sample yang dikomit, bukan bukti produksi. Paket diperiksa oleh [validator #101](release-fixture/README.md) yang sama, dengan binding kandidat/SHA/run fixture yang diharapkan, bukan hanya konsisten di dalam paket sendiri. Target disimpan terpisah sebagai label dummy di scope latihan. Bukti recovery dan penerimaan handoff harus mengikat kandidat, target dan jenis insiden yang sama. Pemeriksaan role membuktikan alur fixture, bukan identitas, independensi, atau otorisasi orang di dunia nyata.

Workflow **Release incident fixture** menyimpan laporan `release-incident.json` sebagai artefak agregat. Tidak ada SHA kandidat, ID run fixture mentah, target, identitas, path, payload, audit mentah, atau exception dalam laporan. Timeline dimulai dari tanggal fixture UTC dan menggunakan offset tetap; `fixture_recovery_seconds` adalah durasi skenario, **bukan** pengukuran RTO nyata. Exit 0 berarti skenario positif dan negatif menghasilkan status yang diharapkan. Exit 1 berarti paket atau latihan gagal, exit 2 berarti argumen CLI ditolak. Kegagalan tidak pernah mengizinkan tindakan.

| Skenario | Yang diperiksa | Hasil yang diharapkan |
| --- | --- | --- |
| `ambiguous_open` dan `ambiguous_reconciled` | Gunakan kembali [pilot runner disposable](../qa/durable-runner-pilot.md): UNKNOWN sebelum bukti terminal; kemudian rekonsiliasi tanpa peluncuran kedua | UNKNOWN menahan handoff dan rilis; setelah observasi terminal terverifikasi, reviewer fixture dapat menerima handoff, tetap HOLD |
| `restore_open` dan `restore_recovered` | [Restore graf proyek #100](project-restore-fixture.md) menolak relasi parent fixture yang rusak sebelum menulis hasil. Graf yang valid dipulihkan ke SQLite baru di memori dan dibandingkan dengan sumber yang tetap utuh | Penolakan restore menahan handoff; roundtrip terverifikasi memungkinkan handoff fixture, tetap HOLD |
| `mismatched_candidate` dan `mismatched_target` | Pemulihan yang tampak berhasil dari scope lain tidak dipakai | `candidate_binding_mismatch` atau `target_mismatch`; insiden masih unresolved; HOLD |

Contoh ringkas untuk `restore_open`: `incident_verified: false`, `verification_reason: "restore_not_verified"`, `handoff_acknowledged: false`, `fixture_handoff_owner: "operator"`, `release_decision: "HOLD"`. Untuk `restore_recovered`, dua field verifikasi/handoff menjadi `true`, tetapi `publish_authorized` dan `rollback_authorized` tetap `false`.

## Urutan handoff (simulasi)

1. **Deteksi dan batasi:** catat jenis insiden, modelkan pembekuan klaim baru, dan jangan mengulang aksi dengan hasil yang belum diketahui.
2. **Pulihkan dan verifikasi:** cocokkan bukti terminal satu attempt atau validasi integritas referensi dari copy yang terisolasi. Bukti hilang, gagal, atau cakupan salah tidak dihitung sebagai pemulihan.
3. **Handoff dan review:** operator meminta review; tanpa penerimaan reviewer yang cocok dan bukti valid, tanggung jawab review fixture tetap pada operator. Reviewer yang menerima paket hanya mengambil giliran review, tidak menyetujui rilis.
4. **Keputusan tetap HOLD:** jalur staging dan keputusan rilis memakai [formulir rilis](release-decision-record.md) dan [QA-2](../qa/qa2-regression-rehearsal.md) secara terpisah. Untuk insiden nyata ikuti prosedur penghentian/escalation dan rollback terotorisasi; jangan menyalin isi tabletop ke catatan bukti operasional.
