# Preflight observasi operator tanpa provider

Dari checkout bersih yang sudah dipasang (`python -m pip install -e .`), jalankan:

```sh
python -m mandor_lab.operator_preflight
```

**Selalu HOLD untuk pilot dan rilis.** Ini observasi atas SQLite disposable yang dibuat oleh perintah sendiri, bukan hasil staging #12/#53. Tidak ada input database/direktori, koneksi jaringan, provider, credential, secret access, release atau publish.

## Start, check, stop

1. **Start.** Perintah menyiapkan direktori temporer unik dan SQLite disposable dengan migrasi checkout, proyek dummy dan konfigurasi aktif melalui registry SQLite canonical. Writer setup ditutup dan WAL diperiksa sebelum observasi. Tidak ada daemon atau proses layanan yang harus dinyalakan.
2. **Check.** Perintah membuka ulang database yang sudah tenang dengan `mode=ro&immutable=1` dan `query_only`, tanpa migrasi, lalu membaca hasil aktual:
   - SQLite runtime version dan versi migrasi schema yang cocok dengan checkout.
   - Keberadaan proyek terikat, pemeriksaan struktur SQLite (`integrity_check`), serta hubungan task/run/step dan pointer/revisi konfigurasi pada proyek itu. Pemeriksaan fisik berjalan pada DB disposable; pemeriksaan hubungan bisnis dibatasi project.
   - Konfigurasi aktif lewat `SQLiteConfigRegistry.active` yang terikat proyek. Laporan memberi versi revisi yang dibaca, bukan payload, ID/path, konfigurasi proyek lain, atau nilai credential.
   - **Emergency brake tetap unknown.** Repo belum punya sumber status runtime lokal yang otoritatif pada jalur ini. Payload konfigurasi, audit display dari fixture, atau input readiness bukan pengganti.
3. **Stop.** Koneksi baca ditutup dan direktori milik perintah dibuang saat selesai. Jika dibatalkan dengan Ctrl+C, tidak ada layanan untuk dihentikan atau provider untuk diputus; cleanup mengikuti penghentian normal proses. Tidak melakukan switch, rotate, revoke, atau rollback credential mana pun.

Exit 0 berarti semua pemeriksaan inti di atas dapat diobservasi secara lokal. Itu **bukan** status ready. Bukti yang hilang, invalid atau beda scope keluar 1 dengan penjelasan `missing` atau `unknown`, tidak diisi oleh contoh. Argumen lain, termasuk path target, keluar 2 sebelum membuka file.

Untuk verifikasi negatif, `--case missing-target|missing-project|missing-config|malformed-target|malformed-config|unsupported-schema|broken-graph|foreign-scope` memilih fixture tetap yang seluruhnya dibuat dan dibuang oleh perintah. Tidak ada field evidence/manifest/boolean eksternal yang dapat dipasok. Hanya hasil agregat terstruktur yang dikeluarkan.

## Bukti dan batasnya

Workflow **Observed operator preflight** menjalankan perintah dan kasus negatif aktual, lalu mengunggah JSON bersama SHA checkout. **CI** juga memeriksa target tidak berubah, scope asing ditolak sebelum akses DB, sidecar aktif tidak diabaikan, dan fixture sinyal brake tidak dianggap otoritatif. [Dry-run operator](operator-fixture-dry-run.md) tetap berguna untuk simulasi protokol yang berbeda; jangan gunakan bukti fixture dari sana sebagai observasi runtime.

Untuk latihan referensi pada [runbook QA-2](../qa/qa2-regression-rehearsal.md), hanya lakukan switch lalu rollback pointer versi referensi dummy dalam fixture yang disetujui. Jangan menghubungi secret manager atau merevoke/merotasi key/credential nyata. Preflight ini tidak menjalankan latihan referensi tersebut, tidak menilai kelayakan provider, dan tidak mengotorisasi staging.
