"""Provider-neutral PR wake-up and callback reconciliation boundary.

This module models signed comment wake-ups as untrusted, bounded input. It does
not send comments, access a provider, resolve credentials, or mutate canonical
domain state. A caller must persist the accepted decision and its acknowledgement
through the normal command/outbox boundary.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{0,127}$")
_SIGNATURE = re.compile(r"^sha256=[0-9a-f]{64}$")
_MAX_PAYLOAD_KEYS = 32
_MAX_PAYLOAD_BYTES = 16_384


class WakeupError(ValueError):
    """Base error for a malformed or unsafe wake-up."""


class WakeupConflict(WakeupError):
    """Raised when a replay or conflicting delivery is observed."""


class WakeupExpired(WakeupError):
    """Raised when a wake-up is outside its validity window."""


class WakeupKind(StrEnum):
    """The two meanings a PR/comment callback may carry."""

    WAKE_UP = "wake_up"
    COMPLETION = "completion"


class WakeupOutcome(StrEnum):
    """Reconciliation outcome returned to the caller."""

    ACCEPTED = "accepted"
    ACKNOWLEDGED = "acknowledged"
    RETRY = "retry"
    RECONCILE = "reconcile"


class EnvelopeSigner(Protocol):
    """Boundary signer; key material is supplied by a trusted caller only."""

    def sign(self, payload: bytes) -> str:
        ...

    def verify(self, payload: bytes, signature: str) -> bool:
        ...


@dataclass(frozen=True)
class HmacEnvelopeSigner:
    """Deterministic local signer used by fixtures and tests.

    The secret is constructor-only boundary input and is never placed in an
    envelope, record, audit payload, or response.
    """

    secret: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.secret, bytes) or len(self.secret) < 16:
            raise ValueError("signing secret must contain at least 16 bytes")

    def sign(self, payload: bytes) -> str:
        digest = hmac.new(self.secret, payload, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    def verify(self, payload: bytes, signature: str) -> bool:
        if not _SIGNATURE.fullmatch(signature):
            return False
        expected = self.sign(payload)
        return hmac.compare_digest(expected, signature)


def _require_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise WakeupError(f"{label} must be an opaque bounded identifier")
    return value


def _require_aware(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise WakeupError(f"{label} must be timezone-aware")
    return value.astimezone(UTC)


def _canonical_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise WakeupError("payload must be an object")
    if len(payload) > _MAX_PAYLOAD_KEYS:
        raise WakeupError("payload contains too many keys")
    try:
        encoded = json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise WakeupError("payload must be JSON serializable") from error
    if len(encoded) > _MAX_PAYLOAD_BYTES:
        raise WakeupError("payload exceeds the bounded size")
    return dict(payload)


@dataclass(frozen=True)
class WakeupEnvelope:
    """Signed, bounded, provider-neutral callback envelope."""

    delivery_id: str
    project_id: str
    pr_number: int
    attempt_id: str
    nonce: str
    kind: WakeupKind
    issued_at: datetime
    expires_at: datetime
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_identifier(self.delivery_id, "delivery_id")
        _require_identifier(self.project_id, "project_id")
        _require_identifier(self.attempt_id, "attempt_id")
        _require_identifier(self.nonce, "nonce")
        if not isinstance(self.pr_number, int) or isinstance(self.pr_number, bool) or self.pr_number < 1:
            raise WakeupError("pr_number must be a positive integer")
        try:
            kind = WakeupKind(self.kind)
        except (TypeError, ValueError) as error:
            raise WakeupError("kind must be wake_up or completion") from error
        issued_at = _require_aware(self.issued_at, "issued_at")
        expires_at = _require_aware(self.expires_at, "expires_at")
        if expires_at <= issued_at:
            raise WakeupError("expires_at must be after issued_at")
        if expires_at - issued_at > timedelta(hours=1):
            raise WakeupError("wake-up lifetime must not exceed one hour")
        payload = _canonical_payload(self.payload)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "issued_at", issued_at)
        object.__setattr__(self, "expires_at", expires_at)
        object.__setattr__(self, "payload", payload)

    def canonical_bytes(self) -> bytes:
        value = {
            "attempt_id": self.attempt_id,
            "delivery_id": self.delivery_id,
            "expires_at": self.expires_at.isoformat(),
            "issued_at": self.issued_at.isoformat(),
            "kind": self.kind.value,
            "nonce": self.nonce,
            "payload": dict(self.payload),
            "pr_number": self.pr_number,
            "project_id": self.project_id,
        }
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")

    def sign(self, signer: EnvelopeSigner) -> str:
        return signer.sign(self.canonical_bytes())

    def safe_dict(self) -> dict[str, Any]:
        return {
            "delivery_id": self.delivery_id,
            "project_id": self.project_id,
            "pr_number": self.pr_number,
            "attempt_id": self.attempt_id,
            "nonce": self.nonce,
            "kind": self.kind.value,
            "issued_at": self.issued_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "payload": dict(self.payload),
        }


@dataclass
class WakeupGuard:
    """Fail-closed signature, binding, expiry, and replay gate."""

    signer: EnvelopeSigner
    replay_window: timedelta = timedelta(minutes=10)
    _seen: dict[tuple[str, str], datetime] = field(default_factory=dict, init=False)

    def accept(
        self,
        envelope: WakeupEnvelope,
        signature: str,
        *,
        expected_project_id: str,
        expected_pr_number: int,
        expected_attempt_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        current = _require_aware(now or datetime.now(UTC), "now")
        if self.replay_window.total_seconds() <= 0:
            raise ValueError("replay_window must be positive")
        if envelope.project_id != expected_project_id:
            raise WakeupConflict("wake-up project binding does not match")
        if envelope.pr_number != expected_pr_number:
            raise WakeupConflict("wake-up PR binding does not match")
        if expected_attempt_id is not None and envelope.attempt_id != expected_attempt_id:
            raise WakeupConflict("wake-up attempt binding does not match")
        if current < envelope.issued_at - self.replay_window:
            raise WakeupExpired("wake-up was issued outside the replay window")
        if current >= envelope.expires_at:
            raise WakeupExpired("wake-up has expired")
        if not self.signer.verify(envelope.canonical_bytes(), signature):
            raise WakeupConflict("wake-up signature is invalid")
        cutoff = current - self.replay_window
        self._seen = {key: seen for key, seen in self._seen.items() if seen > cutoff}
        key = (envelope.delivery_id, envelope.nonce)
        if key in self._seen:
            raise WakeupConflict("duplicate wake-up delivery or nonce")
        self._seen[key] = current


@dataclass(frozen=True)
class WakeupDecision:
    """Safe outcome that the application boundary may persist or enqueue."""

    delivery_id: str
    kind: WakeupKind
    outcome: WakeupOutcome
    attempt_id: str
    reason: str
    retry_count: int = 0

    def safe_dict(self) -> dict[str, Any]:
        return {
            "delivery_id": self.delivery_id,
            "kind": self.kind.value,
            "outcome": self.outcome.value,
            "attempt_id": self.attempt_id,
            "reason": self.reason,
            "retry_count": self.retry_count,
        }


@dataclass
class WakeupReconciler:
    """In-memory fixture reconciler; durable state belongs to the store/outbox."""

    guard: WakeupGuard
    max_retries: int = 3
    _decisions: dict[str, WakeupDecision] = field(default_factory=dict, init=False)
    _retry_counts: dict[str, int] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.max_retries < 0 or self.max_retries > 16:
            raise ValueError("max_retries must be between 0 and 16")

    def receive(
        self,
        envelope: WakeupEnvelope,
        signature: str,
        *,
        expected_project_id: str,
        expected_pr_number: int,
        expected_attempt_id: str | None = None,
        now: datetime | None = None,
    ) -> WakeupDecision:
        self.guard.accept(
            envelope,
            signature,
            expected_project_id=expected_project_id,
            expected_pr_number=expected_pr_number,
            expected_attempt_id=expected_attempt_id,
            now=now,
        )
        reason = (
            "wake-up routed to the attempt boundary"
            if envelope.kind is WakeupKind.WAKE_UP
            else "completion routed to reconciliation"
        )
        decision = WakeupDecision(
            envelope.delivery_id,
            envelope.kind,
            WakeupOutcome.ACCEPTED,
            envelope.attempt_id,
            reason,
        )
        self._decisions[envelope.delivery_id] = decision
        return decision

    def acknowledge(self, delivery_id: str) -> WakeupDecision:
        current = self._decisions.get(delivery_id)
        if current is None:
            raise WakeupError("cannot acknowledge an unknown delivery")
        decision = WakeupDecision(
            current.delivery_id,
            current.kind,
            WakeupOutcome.ACKNOWLEDGED,
            current.attempt_id,
            "wake-up acknowledged without treating it as completion",
            current.retry_count,
        )
        self._decisions[delivery_id] = decision
        return decision

    def retry(self, delivery_id: str, reason: str) -> WakeupDecision:
        current = self._decisions.get(delivery_id)
        if current is None:
            raise WakeupError("cannot retry an unknown delivery")
        if not isinstance(reason, str) or not reason.strip():
            raise WakeupError("retry reason is required")
        count = self._retry_counts.get(delivery_id, 0) + 1
        self._retry_counts[delivery_id] = count
        outcome = WakeupOutcome.RETRY if count <= self.max_retries else WakeupOutcome.RECONCILE
        decision = WakeupDecision(
            current.delivery_id,
            current.kind,
            outcome,
            current.attempt_id,
            reason.strip(),
            count,
        )
        self._decisions[delivery_id] = decision
        return decision

    def reconcile(self, delivery_id: str, reason: str) -> WakeupDecision:
        current = self._decisions.get(delivery_id)
        if current is None:
            raise WakeupError("cannot reconcile an unknown delivery")
        if not isinstance(reason, str) or not reason.strip():
            raise WakeupError("reconciliation reason is required")
        decision = WakeupDecision(
            current.delivery_id,
            current.kind,
            WakeupOutcome.RECONCILE,
            current.attempt_id,
            reason.strip(),
            current.retry_count,
        )
        self._decisions[delivery_id] = decision
        return decision

    def decision(self, delivery_id: str) -> WakeupDecision | None:
        return self._decisions.get(delivery_id)
