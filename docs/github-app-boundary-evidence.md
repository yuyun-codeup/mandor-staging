# GitHub App boundary evidence

PR ini menambahkan boundary provider-neutral untuk issue #10 tanpa menghubungi
GitHub atau memakai credential nyata. Semua HTTP diverifikasi dari
`RecordedHttpTransport` dan fixture eksplisit.

## Kontrol yang dibuktikan

- Installation dan repository allowlist terikat pada ID; repository drift ditolak
  dengan error stabil.
- Private key dan installation token hanya berupa `SecretRef`/`TokenRef`.
  Respons fixture yang memuat raw token, JWT, atau private key ditolak.
- Tracker read dan SCM read/reviewed-head pinning adalah objek capability
  terpisah. Boundary tidak memiliki operasi push, merge, atau publish.
- Webhook verifier menerima abstraksi secret reference; signature gagal, delivery
  duplicate, scope kosong, dan timestamp di luar replay window ditolak.
- Polling hanya membaca recorded fixture dan memetakan 429/5xx menjadi status
  degraded dengan retry metadata.
- `ReviewedHeadPin` mencegah strategi publish melanjutkan jika target head
  berbeda dari head yang direview.

## Batasan dan tahap berikut

- Fixture boundary belum menjadi GitHub App transport produksi. Implementasi
  nyata memerlukan signer JWT, secret manager, HTTPS client, signature
  verification, rate-limit policy, dan health/readiness gate yang direview.
- Boundary ini sengaja tidak menambahkan model provider ke canonical domain.
- Tidak ada write endpoint atau publish/merge side effect; operasi itu memerlukan
  policy gate dan issue lanjutan.
- Dedupe webhook saat ini process-local; transport nyata harus menyimpan delivery
  ID secara durable dan mengikatnya pada project/attempt.
- Jalankan `pytest` dan `ruff check .`; tidak ada test yang memerlukan network.

