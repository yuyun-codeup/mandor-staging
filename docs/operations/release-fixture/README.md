# Memeriksa paket bukti rilis sintetis

Gunakan pemeriksaan ini hanya untuk baris **Fixture CI** pada [formulir serah terima rilis](../release-decision-record.md). Pemeriksaan ini menilai konsistensi data yang diberikan, bukan membuktikan bahwa sebuah run benar-benar berlangsung atau bahwa artefaknya berasal dari GitHub. Ini bukan pengganti evaluator readiness layanan, bukti staging, pilot provider atau sign-off dua orang.

Dari root repo, dengan paket `mandor-lab` terpasang, jalankan:

```sh
python -m mandor_lab.release_evidence < docs/operations/release-fixture/sample.json
```

Contoh keluaran untuk [fixture sintetis](sample.json):

```json
{"fixture_valid": true, "publish_authorized": false, "reason": "fixture_complete", "release_decision": "HOLD"}
```

**Exit 0** berarti paket fixture konsisten, bukan GO. **Exit 1** berarti pemeriksaan ditolak; misalnya mengganti run ID di satu pemeriksaan menghasilkan `binding_mismatch`. Keduanya tetap HOLD. Alat hanya membaca stdin (UTF-8, maksimum 16 KiB), tidak menerima argumen, tidak menulis file dan tidak menghubungi jaringan. Output hanya memuat keputusan tetap, dua boolean dan satu kode alasan, tanpa menampilkan SHA, identitas operator, log atau payload.

## Format v1

Lihat [skema JSON](schema.json). Satu kandidat mendeklarasikan nama sintetis `fixture-…`, SHA Git penuh (40 hex kecil), dan run ID berupa string desimal positif. Setiap baris harus mengulangi ketiganya **persis** dan memakai kelas `fixture-ci`; jangan masukkan bukti staging atau pilot. Entri `pytest` dan `ruff` wajib dan masing-masing hanya sekali, `browser` dan `contract` opsional masing-masing sekali; semua entri harus `pass`. Jangan masukkan metadata operator, referensi privat atau isi bukti. Untuk perubahan yang memerlukan tes tambahan, reviewer tetap memeriksa bukti yang sesuai pada formulir.

Batas kedalaman masukan adalah 16 tingkat objek/array, termasuk wadah paling luar. Tanda kurung di dalam string JSON tidak ikut dihitung. Input hingga 16 KiB yang melebihi batas kedalaman ditolak sebagai `invalid_json`; di atas 16 KiB hasilnya tetap `bundle_too_large` sebelum parsing.

CLI menegakkan kecocokan antarbaris, keunikan nama pemeriksaan, batas byte dan larangan kunci JSON duplikat selain struktur dalam skema. Kode penolakan stabil: `invalid_json`, `unexpected_arguments`, `bundle_too_large`, `invalid_bundle`, `unsupported_format`, `invalid_binding`, `invalid_checks`, `invalid_check`, `invalid_evidence_class`, `binding_mismatch`, `duplicate_check`, `check_not_passed`, `required_check_missing`. Tidak ada auto-promosi; issue staging dan keputusan rilis tetap terbuka sampai bukti terpisah diperiksa.
