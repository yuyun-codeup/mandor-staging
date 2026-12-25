# Simulasi topologi multi-repository dan atomic publish

Issue ini menyelesaikan fitur local/fake untuk topology dan recovery publish.
Kode tidak melakukan resolusi remote, membuka worktree, memanggil SCM, mengirim
network request, membaca credential, atau memberi izin publish.

## Kontrak

- ReviewedTopology berisi satu repository primary dan dependency yang read-only.
  Setiap repository dipin dengan ref dan full object ID.
- PublishPlan hanya dapat menargetkan primary, memakai immutable ordered steps,
  mengekspos lock_order leksikografis yang deterministik, dan menolak target
  dependency, pin drift, duplicate step, dan chain yang tidak konsisten.
- PublishPolicy.HUMAN_REVIEW_ONLY adalah default. publish_authorized selalu false;
  simulator bukan approval dan bukan provider pilot.
- PublishEvent hanya record hasil dari fixture: applied, rejected, atau ambiguous.
  Hasil ambiguous menjadi UNKNOWN/reconciliation, bukan retry buta.
- Rollback memerlukan observed target head yang tepat. Head yang berbeda menjadi
  RECONCILING, bukan dianggap aman.
- Drift pada project, config revision, repository set, role, ref, atau head
  memblokir seluruh event dan tidak mengubah state.
- Semua output diberi evidence_class=synthetic-only dan external_effects=false.

## Menjalankan fixture

Dari checkout bersih:

~~~sh
uv sync --locked
uv run --locked python -m mandor.atomic_publish
uv run --locked pytest tests/test_atomic_publish.py tests/test_repo_topology.py tests/test_topology_rehearsal.py
uv run --locked ruff check .
~~~

CLI hanya mencetak report JSON bounded untuk skenario success, unknown/reconcile,
rollback, dan drift. Fixture marker, repository ref, credential, dan path tidak
ditulis ke output.

## Batas terhadap staging/provider

Hasil CI dan simulator ini hanya memverifikasi kontrak dan failure behavior lokal.
Ia tidak menutup issue production readiness, QA-2, provider E2E, atau release
governance. Rehearsal nyata tetap membutuhkan target staging terisolasi, operator,
reviewer independen, evidence internal, dan keputusan owner. Atomic publish tetap
nonaktif secara default.
