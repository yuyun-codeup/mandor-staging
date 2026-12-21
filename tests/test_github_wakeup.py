from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.github.wakeup import (
    HmacEnvelopeSigner,
    WakeupConflict,
    WakeupEnvelope,
    WakeupExpired,
    WakeupGuard,
    WakeupKind,
    WakeupOutcome,
    WakeupReconciler,
    WakeupError,
)


def make_envelope(
    *,
    kind: WakeupKind = WakeupKind.WAKE_UP,
    now: datetime | None = None,
    delivery_id: str = "delivery-1",
    nonce: str = "nonce-1",
) -> WakeupEnvelope:
    issued_at = now or datetime(2026, 12, 21, 1, 0, tzinfo=UTC)
    return WakeupEnvelope(
        delivery_id=delivery_id,
        project_id="project-1",
        pr_number=35,
        attempt_id="attempt-1",
        nonce=nonce,
        kind=kind,
        issued_at=issued_at,
        expires_at=issued_at + timedelta(minutes=5),
        payload={"message": "wake"},
    )


def test_signed_envelope_is_bound_and_secret_never_enters_safe_payload() -> None:
    signer = HmacEnvelopeSigner(b"fixture-secret-material")
    envelope = make_envelope()
    signature = envelope.sign(signer)

    assert signature.startswith("sha256=")
    assert signer.verify(envelope.canonical_bytes(), signature)
    assert "fixture-secret" not in str(envelope.safe_dict())
    assert envelope.safe_dict()["kind"] == "wake_up"


def test_guard_rejects_wrong_signature_scope_and_replay() -> None:
    signer = HmacEnvelopeSigner(b"fixture-secret-material")
    guard = WakeupGuard(signer)
    envelope = make_envelope()
    signature = envelope.sign(signer)
    now = datetime(2026, 12, 21, 1, 1, tzinfo=UTC)

    guard.accept(
        envelope,
        signature,
        expected_project_id="project-1",
        expected_pr_number=35,
        expected_attempt_id="attempt-1",
        now=now,
    )
    with pytest.raises(WakeupConflict, match="duplicate"):
        guard.accept(
            envelope,
            signature,
            expected_project_id="project-1",
            expected_pr_number=35,
            expected_attempt_id="attempt-1",
            now=now,
        )
    with pytest.raises(WakeupConflict, match="signature"):
        guard.accept(
            make_envelope(delivery_id="delivery-2"),
            "sha256=" + "0" * 64,
            expected_project_id="project-1",
            expected_pr_number=35,
            now=now,
        )
    with pytest.raises(WakeupConflict, match="PR"):
        guard.accept(
            make_envelope(delivery_id="delivery-3"),
            make_envelope(delivery_id="delivery-3").sign(signer),
            expected_project_id="project-1",
            expected_pr_number=36,
            now=now,
        )


def test_expired_and_wrong_attempt_callbacks_fail_closed() -> None:
    signer = HmacEnvelopeSigner(b"fixture-secret-material")
    guard = WakeupGuard(signer)
    envelope = make_envelope()
    signature = envelope.sign(signer)

    with pytest.raises(WakeupExpired):
        guard.accept(
            envelope,
            signature,
            expected_project_id="project-1",
            expected_pr_number=35,
            now=datetime(2026, 12, 21, 1, 6, tzinfo=UTC),
        )
    with pytest.raises(WakeupConflict, match="attempt"):
        guard.accept(
            envelope,
            signature,
            expected_project_id="project-1",
            expected_pr_number=35,
            expected_attempt_id="attempt-2",
            now=datetime(2026, 12, 21, 1, 1, tzinfo=UTC),
        )


def test_reconciler_separates_wakeup_from_completion_and_bounds_retries() -> None:
    signer = HmacEnvelopeSigner(b"fixture-secret-material")
    reconciler = WakeupReconciler(WakeupGuard(signer), max_retries=1)
    now = datetime(2026, 12, 21, 1, 1, tzinfo=UTC)

    wakeup = make_envelope()
    accepted = reconciler.receive(
        wakeup,
        wakeup.sign(signer),
        expected_project_id="project-1",
        expected_pr_number=35,
        now=now,
    )
    assert accepted.kind is WakeupKind.WAKE_UP
    assert accepted.outcome is WakeupOutcome.ACCEPTED
    acknowledged = reconciler.acknowledge("delivery-1")
    assert acknowledged.outcome is WakeupOutcome.ACKNOWLEDGED
    assert "completion" not in acknowledged.reason

    completion = make_envelope(
        kind=WakeupKind.COMPLETION,
        delivery_id="delivery-2",
        nonce="nonce-2",
    )
    completed = reconciler.receive(
        completion,
        completion.sign(signer),
        expected_project_id="project-1",
        expected_pr_number=35,
        now=now,
    )
    assert completed.kind is WakeupKind.COMPLETION
    assert "reconciliation" in completed.reason

    retry = reconciler.retry("delivery-2", "callback delivery failed")
    assert retry.outcome is WakeupOutcome.RETRY
    exhausted = reconciler.retry("delivery-2", "callback delivery failed again")
    assert exhausted.outcome is WakeupOutcome.RECONCILE
    assert exhausted.retry_count == 2


def test_unknown_delivery_cannot_be_acknowledged_or_reconciled() -> None:
    signer = HmacEnvelopeSigner(b"fixture-secret-material")
    reconciler = WakeupReconciler(WakeupGuard(signer))

    with pytest.raises(WakeupError, match="unknown"):
        reconciler.acknowledge("missing")
    with pytest.raises(WakeupError, match="unknown"):
        reconciler.reconcile("missing", "lost callback")
