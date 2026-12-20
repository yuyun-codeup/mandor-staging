# Managed-process runner contract evidence

PR ini menyelesaikan kontrak lokal/fake untuk issue #11 tanpa provider, network,
credential, atau production side effect.

## Kontrol

- `CapabilityManifest` mengharuskan capability dan health eksplisit. Fallback
  hanya dipakai jika dikonfigurasi dan memenuhi seluruh capability; gap gagal
  dengan error stabil.
- `RunnerRequest` hanya membawa attempt/idempotency key, command, timeout,
  heartbeat, opaque account reference, dan retention acknowledgement. Tidak ada
  workflow state, tracker mutation, atau publish credential.
- Lifecycle contract menyediakan launch, status, cancel, resume, heartbeat, dan
  callback. Launch yang ambiguous setelah acceptance disimpan sebagai
  `UNKNOWN`, tidak diulang buta, lalu direkonsiliasi atau di-resume eksplisit.
- Idempotency key dan shared `ManagedProcessStore` membuat replay aman ketika
  objek runner dibuat ulang.
- Heartbeat stale menghasilkan `UNKNOWN`; deadline menghasilkan
  `TIMED_OUT`. Callback delivery ID idempotent dan state transition monotonic.
- Error status provider dipetakan ke `PROVIDER_AUTH_FAILED`,
  `PROVIDER_RATE_LIMITED`, `PROVIDER_UNAVAILABLE`, atau error domain stabil
  tanpa menyimpan raw provider payload.

## Bukti

Test suite mencakup capability gap/fallback, restart/idempotency, launch
ambiguity, heartbeat/deadline timeout, callback replay dan out-of-order,
cancel/resume, retention gate, provider error mapping, dan boundary surface
guard. Jalankan `pytest` dan `ruff check .`.

## Batasan

ManagedProcessStore saat ini in-process dan bukan durable database. Adapter
external-agent berikutnya harus mengimplementasikan kontrak yang sama dengan
durable attempt/recovery records, callback signature/replay gate, health
readiness, account selection, dan retention acknowledgement. Provider-specific
fields tetap berada di adapter boundary; canonical domain tidak berubah.
