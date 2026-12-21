# Penjelasan dry-run kebijakan rilis opsional (#128)

Alat ini membantu operator **menjelaskan snapshot bukti sintetis**, bukan
menjalankan kebijakan, memutuskan rilis, atau memberi kewenangan. Semua
keluaran, termasuk contoh lengkap, selalu `release_decision: "HOLD"`,
`merge_authorized: false`, dan `publish_authorized: false`. Policy yang
tidak dideklarasikan, atau mode manual, juga selalu HOLD.

## Uji dari checkout

Setelah [setup development](../../../README.md#development):

```sh
python -m mandor_lab.release_policy_explanation < docs/operations/release-policy-fixture/review-only.json
python -m pytest -q tests/test_release_policy_explanation.py tests/test_release_evidence.py
```

Contoh hasil untuk fixture lengkap:

```json
{"eligibility":"HUMAN_REVIEW_ONLY","merge_authorized":false,"publish_authorized":false,"reason":"human_review_only","release_decision":"HOLD"}
```

Untuk melihat kondisi negatif, salin fixture ke file sementara dan pilih
`emergency_brake: "engaged"` atau ganti nilai `scope.project` dengan alias
`fixture-other` tanpa mengubah `policy.scope.project`. Jalankan perintah
yang sama dengan file sementara. Hasilnya HOLD dengan kode
`emergency_brake` atau `project_mismatch`. Hapus salinan bila sudah selesai.
**Exit 0** berarti evaluasi sintetik selesai (termasuk HOLD), **exit 2**
berarti input tidak dapat diterima. Keduanya **bukan** gate eksekusi.

## Data dan hasil yang diperiksa

- Scope terdiri dari alias sintetis project/repository dan strategy
  `merge` atau `publish`; ketiganya harus sama dengan scope opt-in
  pada fixture. `optional_dry_run` adalah label masukan demonstrasi,
  bukan flag tersimpan atau enablement.
- Head kandidat yang ditinjau harus sama dengan observasi kandidat;
  pin target yang di-review dan observasi target juga harus sama.
  Tidak ada resolusi Git atau request SCM.
- Alias reviewer harus berbeda dari penulis dan role harus memiliki hak
  review dalam matriks lokal. Ini bukan verifikasi identitas live.
- Pakai ulang [validator bukti CI fixture](../release-fixture/README.md)
  untuk pytest/Ruff dan ikatan kandidat/commit/run. Commit bundle harus
  sama dengan head yang ditinjau. Jendela bukti paling lama satu jam,
  waktu selesai tidak boleh melewati `as_of`, dan waktu tepat pada expiry
  sudah kedaluwarsa. Semua waktu adalah UTC sintetis dari input, bukan
  waktu layanan sebenarnya.
- Manifest sintetis memerlukan `scm.reviewed_head_pin` dan capability
  strategy yang dipilih (`scm.merge` atau `publisher.publish`).
  Emergency brake harus tercatat disengaged; keadaan unavailable juga
  menahan.
- Output hanya memuat label hasil, dua flag false, keputusan HOLD, dan
  **satu kode alasan tetap**. Alias, head, run ID, capability yang
  dimasukkan, identitas, exception, credential dan payload tidak
  ditampilkan. Stdin UTF-8 dibatasi 32 KiB; input tak dikenal/duplikat,
  argumen tambahan dan data production tidak diterima sebagai izin.

Kategori alasan dapat ditemukan di `Reason` pada
`src/mandor_lab/release_policy_explanation.py`; urutan pemeriksaan bersifat
tetap. Dry-run ini tidak memvalidasi provenance bukti, digest artefak #126
atau respons insiden #125. Tidak ada runner, publisher, endpoint, eligibility
allow-list produksi, override, merge, deploy, network atau read kredensial.

Workflow **Optional release policy fixture** membuktikan skenario
positif/negatif dan mengunggah response contoh saja (tanpa input).
[#30](https://github.com/yuyun-codeup/mandor-staging/issues/30) tetap
terbuka untuk pilot nyata dan persetujuan terpisah. Rehearsal staging #12
dan provider E2E #13 tidak digantikan oleh hasil ini.
