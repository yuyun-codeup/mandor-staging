# Local/fake readiness evaluator evidence

PR ini menambahkan evaluator readiness typed untuk issue #55. Evaluator hanya
memproses evidence yang di-inject dari local/fake boundary. Ia tidak melakukan
deployment, network call, credential resolution, publish, merge, atau mutation
canonical state.

## Checks dan reason code

Evaluator memeriksa:

- project scope;
- config revision;
- schema version dan storage integrity;
- required capability presence/health;
- secret references sebagai opaque reference yang available;
- queue depth, outbox age, dead-letter count, dan recovery count;
- backup validity/freshness;
- audit availability;
- emergency publish brake.

Evidence yang hilang, invalid, atau degraded menghasilkan readiness false dengan
stable reason code. Tidak ada default yang mengubah missing evidence menjadi
ready. Output safe hanya berisi check name, pass/fail, reason code, dan pesan
operator-safe; secret reference names tidak dipantulkan.

Liveness hanya menjawab apakah proses hidup. Liveness true bukan readiness true
dan bukan izin publish. Readiness output selalu publish_authorized=false;
reviewed-head, target-head, policy revision, dan approval manusia tetap gate
terpisah.

## Bukti test

tests/test_readiness.py mencakup success path, schema/integrity/config,
capability/secret, queue/outbox/dead-letter/recovery threshold, backup/audit/
emergency brake, project mismatch, missing metric, redaction, dan invalid input.
Test berjalan tanpa network atau credential.

## Batasan external-gated

- Real staging measurements, SQLite contention window, backup restore rehearsal,
  dan SLO owner sign-off tetap mengikuti docs/production-readiness.md.
- Secret availability di sini hanya status reference; evaluator tidak mengambil
  nilai secret.
- Provider health, key rotation execution, deployment config, and production
  approval tetap dilakukan pada stage gate eksternal.
