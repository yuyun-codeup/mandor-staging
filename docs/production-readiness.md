# Production readiness gate

Dokumen ini adalah checklist staging dan desain rehearsal untuk issue #12. Ia
tidak melakukan deployment, tidak menghubungi provider, dan tidak mengaktifkan
publish/merge otomatis. Semua angka SLO di bawah berstatus **provisional** sampai
measurement staging dilampirkan.

## Stage gate dan owner

| Gate | Owner | Bukti minimum | Status/stop condition |
| --- | --- | --- | --- |
| Build, migration, dan rollback | Release/Platform | commit SHA, artifact digest, migration compatibility matrix, isolated restore | Stop bila migration gagal, backup tidak dapat diverifikasi, atau binary tidak membaca schema |
| Storage dan recovery | Store/Operations | backup manifest, restore row/hash check, outbox replay, audit fingerprint | Readiness false bila integrity check gagal atau state masih UNKNOWN/RECONCILING |
| Capability dan secret | Platform/Security | capability manifest, secret references reachable, no raw secret scan | Fail closed bila capability/secret hilang; jangan fallback implicit |
| Runner dan provider boundary | Runner/Integration | contract/failure tests, degraded error mapping, allowlist evidence | Tidak ada live provider side effect sebelum gate approval |
| Observability dan SLO | SRE/Operations | metrics, traces, audit query, alert test, measured latency/lock evidence | SLO tetap provisional bila measurement belum direkam |
| Access dan emergency brake | Security/Reviewer | actor/action/target/outcome audit, brake-on test, reviewer independence | Publish/merge tetap human-gated; stop bila audit tidak append-only |

## Deployment config fail-closed

Konfigurasi staging/production harus mempunyai revision ID dan owner. Contoh
field berikut adalah kontrak dokumentasi, bukan file credential:

- environment, config_revision_id, required_capabilities,
  required_secret_refs, repository_allowlist, artifact_backend,
  retention_policy, publish_approval_required=true, dan emergency_brake.
- Missing capability, missing secret reference, invalid repository allowlist,
  migration mismatch, atau degraded required dependency membuat readiness
  false. Tidak boleh memakai default provider, credential, atau route yang
  tidak dideklarasikan.
- publish_approval_required tidak boleh dimatikan oleh worker atau callback.
  Perubahan policy memerlukan config revision, reviewer identity, dan audit.
- Local/fake CI harus tetap berjalan tanpa network dan tanpa real credential.

### Health dan readiness

**Liveness** hanya menunjukkan proses dapat menjawab health query. **Readiness**
memerlukan seluruh checks berikut:

1. schema version sesuai binary dan PRAGMA integrity_check lulus;
2. capability manifest lengkap dan health required route true;
3. secret references tersedia sebagai reference (nilai secret tidak pernah masuk
   response/log/DB);
4. queue/outbox/dead-letter/recovery tidak melanggar threshold;
5. backup terakhir masih dalam window, restore drill terakhir lulus;
6. audit, correlation, dan emergency brake dapat dibaca.

Readiness bukan izin publish. Publish/merge tetap membutuhkan reviewed-head,
target-head, policy revision, dan approval manusia.

## SLO provisional dan retention

Owner harus mengganti target provisional berikut dengan hasil measurement staging
sebelum production gate:

| SLI | Target awal | Window | Owner | Alert/stop |
| --- | --- | --- | --- | --- |
| Command accepted tanpa storage error | >= 99.9% | 30 hari | Store | readiness false bila error beruntun |
| Queue dispatch outcome/reconcile | >= 99% < 60 detik | 7 hari | Scheduler | tahan claims bila UNKNOWN menumpuk |
| Outbox age | p95 < 60 detik | 7 hari | Operations | stop consumer retry loop |
| Recovery completion | >= 99% < 15 menit | 30 hari | Operations | manual reconciliation |
| Audit write availability | >= 99.9% | 30 hari | Security | stop mutation bila audit gagal |
| Backup restore verification | 100% rehearsal lulus | per release | Release | no release bila gagal |

Retention awal, menunggu keputusan compliance:

- audit/access evidence: 365 hari;
- outbox delivery dan correlation detail: 30 hari;
- dead-letter/recovery evidence: 90 hari;
- local artifact content: 30 hari setelah retention acknowledgement;
- secret values: tidak disimpan; hanya reference/revision dan rotation metadata.

Setiap penghapusan harus menghasilkan audit metadata tanpa payload privat.
Restricted artifact access selalu diaudit.

## Failure-drill runbook

| Drill | Langkah aman | Bukti | Resume condition |
| --- | --- | --- | --- |
| Process crash setelah launch | tandai attempt UNKNOWN; lookup idempotency key; jangan launch ulang buta; reconcile/resume eksplisit | attempt state, external handle, recovery record | operator menyetujui observed outcome |
| Provider outage/rate limit | map ke stable degraded error, hormati retry-after, hentikan hot loop | error code, retry count, degraded health | provider health pulih dan queue age normal |
| SQLite contention | catat lock wait/busy/transaction latency, throttle claims, jangan menaikkan timeout tanpa data | measurement file dan run ID | contention di bawah threshold selama window |
| Notification failure | domain mutation dan outbox tetap committed; retry bounded; poison item ke dead-letter | event ID, consumer attempts, dead-letter | consumer sehat dan replay terkontrol |
| Backup/restore | backup ke destination baru, verify SHA/integrity/schema/counts, restore isolated, inspeksi outbox/audit | BackupManifest, restore report | human memilih isolated copy; tidak replace live otomatis |
| Rehearsal switch/rollback referensi | pindahkan pointer versi referensi dummy, cek route fixture termasuk referensi unavailable, lalu rollback pointer; tanpa secret manager, revoke atau rotasi credential nyata | status switch/rollback dan route fixture, tanpa nilai | hasil fixture saja; tindakan credential nyata memerlukan izin dan proses terpisah |
| Audit/integrity drift | hentikan mutation/publish, hitung fingerprint, simpan evidence aman | mismatch digest dan actor action | integrity dipulihkan atau operator eskalasi |
| Emergency publish brake | stop publish claims; pertahankan review evidence; cek reviewed/target head | brake audit event | human approval baru setelah target/policy check |

Failure drill tidak boleh mengirim payload provider atau secret ke log. Bila bukti
tidak aman, drill berhenti dan readiness tetap false.

## Rollback dan release checklist

Sebelum berganti operator atau memutuskan promosi, isi [formulir serah terima rilis dan keputusan GO / NO-GO](operations/release-decision-record.md) di catatan perubahan terbatas. Gunakan checklist berikut sebagai prosedur, bukan sebagai bukti bahwa rilis sudah disetujui.

1. Freeze claims baru dan publish/merge side effects.
2. Catat current commit, config revision, schema version, queue/outbox/recovery
   counts, audit fingerprint, dan backup manifest.
3. Jalankan migration forward pada copy terisolasi; tidak ada destructive
   downgrade ke binary yang tidak membaca schema.
4. Restore isolated copy; verifikasi integrity, hashes, row counts, outbox replay
   idempotency, dan audit continuity.
5. Jalankan full local/fake tests, Ruff, security guards, dan failure matrix.
6. Review release diff serta capability/secret/repository allowlist; two-person
   approval untuk boundary produksi.
7. Roll forward ke release yang kompatibel. Jika gagal, keep claims frozen,
   preserve evidence, dan operator memilih restore. Jangan auto-publish/merge.
8. Setelah resume, monitor SLO window dan reconciliation backlog; tutup gate hanya
   dengan bukti terlampir.

## Open evidence

- docs/security-reliability-evidence.md mencakup backup/restore, audit
  fingerprint, callback replay, dan failure runbook lokal.
- docs/managed-runner-contract-evidence.md mencakup runner timeout, restart,
  ambiguity, callback, dan capability fallback.
- docs/github-app-boundary-evidence.md mencakup provider fixture boundary.
- docs/observability/advanced-local-slice.md mencakup projection/metrics local.
- SQLite contention measurement dan SLO target replacement harus dilampirkan dari
  staging rehearsal; dokumen ini tidak mengklaim production readiness.
