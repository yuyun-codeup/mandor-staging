# Release governance dan tabletop insiden (fixture)

Issue #187 menambahkan evaluator typed untuk keputusan rilis dan simulator
tabletop insiden yang hanya local/fake. Modul tidak menghubungi provider,
membaca credential, menulis target, menjalankan rollback, atau memberi wewenang
publish/release. Evidence staging, pilot provider, dan keputusan GO dua orang tetap
merupakan gate eksternal.

## Kontrak governance

ReleaseCandidate memuat commit, target, config revision, reviewed-head,
capability, fencing token, bukti backup/restore, retention, audit, UNKNOWN,
rollback, dan dua approval sebagai nilai opaque fixture. evaluate_release
menjalankan preflight:

- secret_safety, capability, fencing, duplicate, backup_restore, retention,
  audit, unknown, dan rollback;
- reviewed-head drift, target drift, dan independent owner/reviewer approval;
- NO-GO untuk secret material, stale fencing, duplicate mutation, drift, atau
  unresolved UNKNOWN;
- HOLD bila evidence atau approval belum lengkap;
- GO hanya bila semua fixture checks lulus dan caller eksplisit meminta
  request_go=True.

Walaupun evaluator menghasilkan GO untuk fixture lengkap, publish_authorized
dan rollback_authorized selalu false. Default tanpa request_go adalah HOLD.

## Incident rehearsal

IncidentScenario berisi UNKNOWN attempt, backup/restore mismatch, secret
exposure, duplicate mutation, stale fencing, retention gap, dan rollback failure.
RehearsalLedger mengikat event_id ke digest payload:

- replay dengan event dan payload yang sama menghasilkan replayed tanpa efek kedua;
- event ID yang sama dengan payload berbeda menghasilkan conflict dan NO-GO;
- ledger dan report dibatasi jumlah event dan ukuran JSON;
- report meredaksi key secret/token/password/credential serta path filesystem.

Semua output diberi evidence_class=synthetic-only dan
external_effects=false. HOLD pada report fixture tidak boleh disalin sebagai
bukti staging atau sign-off.

## Menjalankan

~~~sh
uv sync --locked
uv run --locked pytest tests/test_release_governance.py
uv run --locked ruff check src/mandor/release_governance.py tests/test_release_governance.py
uv run --locked python -m mandor.release_governance
uvx --from . mandor --version
~~~

CLI tanpa argumen mencetak evaluator fixture (HOLD) dan seluruh skenario. CLI
incident <scenario> menjalankan satu skenario. Argumen lain ditolak fail-closed.

## Batas operator

Untuk rehearsal nyata, operator harus memakai target staging terisolasi, SHA
yang dibekukan, backup/restore terpisah, referensi key (bukan secret), pengukuran
contention/SLO/retention, reviewer independen, dan keputusan owner. Skenario
simulator membantu menyiapkan runbook dan regression test, tetapi tidak
menghapus gate #12/#53/#13/#36 dan tidak mengizinkan deploy.
