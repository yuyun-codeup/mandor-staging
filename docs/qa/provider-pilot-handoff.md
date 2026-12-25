# Pilot provider terekam dan handoff (#191)

Fixture ini memeriksa satu alur pilot provider secara utuh tanpa menghubungi
provider, runner eksternal, jaringan, staging, atau production. Jalur yang
dipakai adalah boundary GitHub App/SCM terekam, managed runner sintetis,
SQLite disposable, callback bertanda tangan fixture, dan rekonsiliasi setelah
restart.

Jalankan dari checkout bersih:

```sh
uv sync --locked
uv run --locked python -m mandor provider-pilot
uv run --locked pytest tests/test_provider_pilot.py tests/test_recorded_runner_pilot.py
uv run --locked ruff check src tests
```

Perintah tidak menerima path atau manifest eksternal. Output JSON hanya
agregat, memiliki `evidence: "synthetic-only"`, `external_effects: false`,
`release_decision: "HOLD"`, dan `publish_authorized: false`. `uvx` dapat
memeriksa wheel yang sama dari direktori kosong setelah build:

```sh
uv build
uvx --offline --from dist/mandor-*.whl mandor provider-pilot
```

## Manifest typed

`mandor.provider_pilot.PilotManifest` menetapkan project, repository utama,
tracker, runner, reviewed head, config revision, authorization scope, dan
human gate. Semua nilai adalah opaque reference yang dibatasi panjangnya.
Manifest fixture tidak memuat token atau private key, dan human gate selalu
berhenti pada `HOLD`. Raw token, bearer value, field tak dikenal, dan nilai
gate yang tampak mengizinkan publish ditolak sebelum fixture berjalan.

## Skenario yang dijalankan

| Skenario | Bukti fixture | Batas yang tetap berlaku |
| --- | --- | --- |
| `verified` | Read tracker/SCM terekam, reviewed-head pin, dispatch satu kali, audit dan lifecycle runner | Bukan read/write ke GitHub nyata |
| `callback_replay` | Wake-up/hasil callback, duplicate delivery dan nonce aman setelah reopen | Tidak mengesahkan callback provider nyata |
| `unknown_reconcile` | Launch ambigu tetap `UNKNOWN`, completion terverifikasi direkonsiliasi tanpa blind retry | Tidak membuktikan observasi runner eksternal |
| `target_drift` | Head berbeda dari reviewed pin ditolak fail-closed sebelum launch | Tidak menyatakan target staging aman |
| `rate_limit` | HTTP 429 dipetakan menjadi degraded dengan retry-after terbatas dan tanpa retry otomatis | Tidak mengukur kuota provider |
| `outage` | HTTP 503 dipetakan menjadi unavailable/degraded tanpa side effect | Bukan availability/SLO staging |
| `secret_reference` | Response yang membawa raw credential ditolak | Tidak pernah membaca secret manager |
| `manifest_scope` | Scope credential-shaped dan scope malformed ditolak | Tidak memberi otorisasi |
| `publish_gate` | Human review tetap dibutuhkan dan publish tetap false | Tidak ada publish/merge/deploy |

Semua audit dan idempotency record dibuat di database fixture sekali pakai.
Output tidak memuat raw payload, secret, path temporary, atau provider URL.

## Handoff owner untuk pilot nyata

Laporan fixture **tidak** menutup issue staging atau provider. Sebelum pilot
nyata, owner/operator dan reviewer independen wajib mengisi seluruh field ini
untuk exact candidate dan window:

`commit_sha`, `workflow_run_id`, `environment`, `operator`,
`independent_reviewer`, `config_revision`, `exact_commands_digest`,
`evidence_digest`, `audit_ids`, `expected_observed_states`,
`recovery_result`, `rollback_path`, `blockers_and_residual_risk`, dan
`stop_resume_condition`.

Issue #12/#53 (staging rehearsal), #13 (provider sandbox), dan #36 (release
decision) tetap **HOLD**. Akses provider, credential reference, target,
operator, reviewer, dan keputusan GO/NO-GO harus disiapkan secara terpisah
oleh pemilik. Hasil fixture tidak boleh dipakai sebagai bukti staging,
provider nyata, publish, atau release.
