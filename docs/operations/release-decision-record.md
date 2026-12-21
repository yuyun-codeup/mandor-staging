# Serah terima rilis dan keputusan GO / NO-GO

Salin formulir kosong ini ke catatan perubahan **dengan akses terbatas**. Satu catatan untuk satu kandidat, satu target, dan satu jendela. Repositori ini publik: jangan tempelkan log mentah, identitas operator, alamat internal, nilai atau nama secret, atau tautan privat di issue/PR. Di tracker publik, cukup catat status yang boleh dibagikan.

**Status awal: HOLD.** Formulir, merge PR, atau CI hijau bukan persetujuan rilis. Formulir ini tidak menjalankan perintah. Untuk prosedur, gunakan [checklist rilis dan rollback](../production-readiness.md), [formulir bukti per drill](../qa/qa2-regression-rehearsal.md), dan [protokol contention SQLite](sqlite-contention-evidence.md).

Untuk memeriksa **baris Fixture CI saja**, gunakan [validator paket bukti sintetis](release-fixture/README.md). Hasil valid tetap HOLD dan tidak membuktikan staging atau pilot provider.

Untuk latihan insiden tanpa tindakan produksi, jalankan [tabletop operator rilis](release-incident-tabletop.md). Timeline simulasi dan penerimaan reviewer fixture bukan sign-off.

## Kandidat dan penanggung jawab

- Kandidat (commit SHA lengkap, digest artefak, revisi konfigurasi, versi skema):
- Target dan batas perubahan (satu lingkungan, komponen, fitur/flag yang berubah):
- Jendela mulai/akhir beserta zona waktu dan batas keputusan rollback:
- Operator saat ini / pengganti / kontak eskalasi internal:
- Pemilik keputusan / reviewer independen / pemilik rollback:
- Versi terakhir yang disetujui dan kompatibilitas skema untuk pemulihan:

## Bukti untuk kandidat ini

Isi setiap baris dengan **lulus**, **gagal**, atau **belum ada**, serta referensi dalam catatan terbatas. Kolom kosong bukan lulus.

| Kelas bukti | Yang diperiksa | Status, SHA/digest, run ID dan waktu | Reviewer / catatan perbedaan |
| --- | --- | --- | --- |
| Fixture CI | Regresi dan lint pada kandidat; tes browser/kontrak jika terdampak. Tidak membuktikan staging. | | |
| Staging nyata ([#12](https://github.com/yuyun-codeup/mandor-staging/issues/12), [#53](https://github.com/yuyun-codeup/mandor-staging/issues/53)) | Hasil drill, integritas restore dan audit, rotasi referensi, pengukuran SLO/retention dan contention; rujuk bukti per skenario, jangan salin payload. | | |
| Pilot provider ([#13](https://github.com/yuyun-codeup/mandor-staging/issues/13)) | Hasil pilot terbatas, batas yang diuji, keputusan dan pembatasan. Mock bukan hasil pilot. | | |

Jika bukti berasal dari SHA, digest, atau konfigurasi yang berbeda, tandai perbedaannya dan tahan keputusan sampai reviewer menilai ulang. Untuk rehearsal lokal, isi baris fixture saja dan biarkan keputusan produksi **HOLD**.

## Keputusan dan eskalasi

- **HOLD:** bukti wajib belum ada, kandidat/target berubah, jendela berakhir atau penanggung jawab tidak tersedia. Catat yang kurang, siapa yang menindaklanjuti, dan kapan ditinjau ulang.
- **NO-GO:** ada indikasi paparan secret, kegagalan fencing/audit/restore, efek ganda, atau keadaan UNKNOWN yang belum direkonsiliasi. Jangan memulai promosi; bila pekerjaan sudah berlangsung, ikuti prosedur berhenti di bawah.
- **GO:** hanya untuk kandidat, target, dan jendela di atas, setelah semua bukti wajib dinilai dan persetujuan dua orang tercatat. Bukan izin otomatis untuk publish atau deploy.

Keputusan / alasan / waktu dengan zona:  
Pemilik keputusan dan reviewer independen (persetujuan terpisah):  
Langkah berikutnya, pemilik, tenggat dan kondisi untuk menilai ulang:

## Jika harus berhenti atau berganti operator

Bekukan claim baru dan side effect; catat fase terakhir, antrean/outbox/UNKNOWN, fingerprint audit, serta referensi backup. Jangan mengulang publish, menurunkan skema secara destruktif, atau menimpa database aktif. Pemilik rollback memilih tindakan yang kompatibel sesuai checklist dan memverifikasi restore pada salinan terisolasi. Untuk resume, perlukan hasil pemeriksaan integritas, rekonsiliasi, dan persetujuan baru.

- Kondisi pemicu, tindakan yang **benar-benar** diambil, waktu dan referensi audit:
- Pengamatan sesudah perubahan atau rollback: jendela, indikator, hasil, sisa UNKNOWN, dan siapa yang memantau:
- Handoff: operator keluar / penerima / waktu penerimaan / langkah pertama / batas eskalasi:
- Status akhir: HOLD / NO-GO / GO; siapa yang mengonfirmasi dan kapan:

Jika penerima belum mengonfirmasi, pemilik sebelumnya tetap bertanggung jawab. Jangan mencatat pemulihan, sign-off, atau penerimaan yang belum terjadi.
