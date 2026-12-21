# Verifikasi bukti object store di batas review lokal

Setelah memasang checkout (`python -m pip install -e .`), jalankan:

```sh
python -m mandor_lab.artifacts.review_rehearsal
```

Perintah menggunakan SQLite disposable, data/konfigurasi sintetis, dan adapter fake yang sudah ada. Tidak menerima argumen/path/kredensial. Ia menyiapkan review sintetis melalui fixture owner yang sudah ada, lalu **hanya membaca** bukti tersebut. Ini bukan jalur approval baru, bukan API publish, dan hasilnya selalu `publish_authorized: false` bahkan ketika evidence lulus. Jalur publisher lokal yang lama tetap membutuhkan gate dan reviewer yang sah untuk fixture itu, dan tidak menerima backend object store dari pemeriksaan ini.

## Syarat bukti

- Scope proyek pada binding gate, review, attempt sukses, artifact, konfigurasi aktif, dan manifest harus sama. Konfigurasi proyek menetapkan backend `fake-object`; verifier hanya menerima tipe konkret `FakeObjectStorage`, dan menolak transport lain sebelum memanggil `head`/`get`. Revision harus cocok dengan snapshot run dan policy operasi review. Manifest dan expected reviewed head dipasok oleh fixture tepercaya, bukan dari object-store metadata.
- Query menggunakan binding review/gate yang sama dengan fixture lama. Head pada approval, operasi, dan snapshot harus sama. Digest SHA-256 kanonis, URI, ukuran, MIME type, dan producer attempt terikat pada manifest; isi objek dihitung ulang lewat verifier yang sudah ada. Benda yang tersedia di proyek lain bukan fallback.
- Metadata selesai saja tidak cukup: isi hilang, korup, upload belum final, perbedaan digest/head, atau outage menolak. Tidak ada perubahan approval, review, publish state, ref, atau event.

Perintah memeriksa hasil positif, membuka ulang database dengan koneksi baru, membangun ulang fake object store dari artefak fixture lokal yang sama, lalu melakukan pengecekan yang sama. Ini membuktikan binding SQLite dan reproducibility guard, **bukan** persistensi fake object store antarproses. Output JSON hanya label `synthetic-only`, kode hasil per kasus, dan boolean; tidak memuat bytes, ID, atau exception backend. Kegagalan ekspektasi keluar 1.

Workflow **Object review fixture evidence** menjalankan perintah yang sama. Suite **CI** juga menguji scope lintas proyek, config pinning, digest/head drift termasuk saat record SQL sama-sama berubah, gate tanpa approval, metadata salah, outage saat metadata maupun isi dibaca, serta penolakan transport lain tanpa akses. #12 dan #32 tetap terbuka; tidak ada aktivitas staging/provider, jaringan, atau rilis.
