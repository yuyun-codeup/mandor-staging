# Kontrak query liveness dan readiness (local/fake)

PR ini menambahkan query eksplisit pada ApplicationBoundary:

- query name liveness, tanpa project scope, membaca liveness probe yang di-inject;
- query name readiness, wajib menerima project_id dan membaca evidence source
  local/fake yang di-inject.

Tidak ada query yang mengambil credential, menghubungi provider, atau mengubah
canonical state. Output readiness selalu publish_authorized=false dan bukan izin
publish/merge/approval.

## Perilaku fail-closed

- Evidence source tidak dikonfigurasi: response tetap operator-safe dengan
  ready=false dan reason_code evidence_unavailable.
- Evidence source mengembalikan tipe salah, malformed, atau melempar exception:
  error envelope invalid_request stabil; exception/raw payload tidak diteruskan.
- Evidence project berbeda dari project_id query: response berhasil dibaca tetapi
  ready=false dengan reason_code project_scope_mismatch.
- Liveness tidak dikonflasikan dengan readiness. Liveness true tidak mengubah
  readiness, dan liveness source yang hilang menghasilkan alive=false.
- Check output mewarisi redaction transport dan tidak memantulkan secret
  reference names atau provider payload.

## Batasan

Evidence ini hanya seam injected local/fake. Measurement staging, provider health,
secret resolution/key rotation, backup rehearsal, owner sign-off, dan go/no-go
tetap external-gated sesuai docs/production-readiness.md dan issue #12.

## Kontrak regression

Invalid request and probe-failure paths are part of the local/fake contract:

- readiness tanpa, kosong, whitespace, atau non-string project_id menghasilkan
  error envelope `invalid_request` dengan correlation ID yang dipertahankan;
- liveness probe yang melempar exception atau mengembalikan non-bool menghasilkan
  `invalid_request` tanpa raw exception, secret, atau payload;
- invalid query tidak memutasi canonical state dan tidak menambahkan
  `publish_authorized`; test matrix berada di
  `tests/test_readiness_boundary.py`.

Semua bukti di bagian ini adalah regression test local/fake, bukan evidence
staging atau production.

## Preflight evidence lookup

Validasi project scope dijalankan sebelum evidence lookup. Regression matrix
memastikan request dengan project_id missing, kosong, whitespace, atau non-string
menghasilkan invalid_request tanpa memanggil readiness_evidence callable/mapping.
Kontrol project valid memanggil evidence source tepat satu kali. Bukti ini
hanya local/fake dan tidak menyatakan provider atau staging telah diuji.
