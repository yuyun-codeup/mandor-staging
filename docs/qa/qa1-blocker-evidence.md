# QA-1 blocker evidence

Status: **BLOCKED**, bukan bukti kelulusan milestone.

Fixture branch ini mengeksekusi dua assertion regression sebagai
\`xfail(strict=True)\`. CI tetap hijau sambil mempertahankan bukti bahwa
acceptance baru #7 belum terpenuhi. Jika implementasi memperbaiki blocker,
assertion akan berubah menjadi XPASS dan CI sengaja gagal sampai marker
\`xfail\` dihapus.

## Blocker terverifikasi

| Acceptance | Evidence | Observed |
| --- | --- | --- |
| Step exclusivity | \`tests/test_qa1_blockers.py::test_concurrent_attempts_for_one_step_are_rejected_or_policy_gated\` | Dua idempotency key dapat membuat dua attempt untuk step yang sama. Belum ada step-scoped lease atau kebijakan concurrent yang terdokumentasi. |
| Expired lease fencing | \`tests/test_qa1_blockers.py::test_expired_lease_cannot_mutate_a_fenced_row\` | \`fenced_compare_and_set\` hanya memeriksa version/token. Row masih dapat ditulis setelah \`expires_at\`. |
| Missing-artifact/target-drift recovery visibility | Existing artifact dan head-drift tests membuktikan error lokal, tetapi \`Scheduler.recovery_scan\` belum memeriksa artifact references atau publish operations. | Belum ada recovery item/audit state yang dapat dilihat operator untuk dua kondisi tersebut. Ini adalah gap integration, bukan alasan untuk membuka provider. |

## Bukti yang sudah lulus

- E2E empty database sampai fake/local publish, restart, audit, dan outbox
  berada pada PR #39 yang sudah masuk \`main\`.
- Artifact digest/missing/corrupt, approval gate, reviewed-head pinning, target
  drift, duplicate event, dead-letter, dan import boundary memiliki test hijau.
- Tidak ada network call, provider account, credential nyata, transport, UI, atau
  production side effect.

## Required follow-up sebelum #7 ditutup

1. Pilih dan dokumentasikan kebijakan step exclusivity; default aman adalah
   menolak concurrent attempt untuk step yang sama.
2. Validasi lease expiry pada setiap fenced mutation dengan error
   \`lease_lost\`, bukan hanya stale fencing token.
3. Tambahkan recovery scan dan audit evidence untuk artifact missing/corrupt serta
   target drift, dengan state yang terlihat dan retry/re-review yang aman.
4. Hapus marker \`xfail\` hanya setelah regression assertions lulus pada clean
   checkout.

Sampai tiga blocker ini selesai dan bukti CI hijau, #7 tetap terbuka dan
transport/provider/API/UI tetap tertutup.
