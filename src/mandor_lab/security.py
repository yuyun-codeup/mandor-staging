"""Fail-closed helpers for security and reliability boundaries.

These helpers are deliberately provider-neutral. They are suitable for the
foundation and fake-adapter slice; provider transports must apply equivalent
checks at their own boundary.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mandor_lab.domain.errors import DomainError, ErrorCode

_SAFE_SECRET_KEYS = {"secret_ref", "secret_revision", "secret_scope"}
_SENSITIVE_MARKERS = (
    "token",
    "secret",
    "password",
    "credential",
    "private_key",
    "authorization",
    "api_key",
    "access_key",
    "client_secret",
    "cookie",
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?:token|secret|password|api[_ -]?key|private[_ -]?key)"
    r"\s*[:=]\s*[^\s,;]+"
)
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def _normalise_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", key.casefold()).strip("_")


def is_sensitive_key(key: str) -> bool:
    """Return whether a field name could carry secret material."""

    normalised = _normalise_key(key)
    return any(marker in normalised for marker in _SENSITIVE_MARKERS)


def _looks_like_secret(value: str) -> bool:
    return bool(
        _BEARER_RE.search(value)
        or _ASSIGNMENT_RE.search(value)
        or _PRIVATE_KEY_RE.search(value)
    )


def assert_secret_reference_only(value: Any, *, path: str = "payload") -> None:
    """Reject raw secret fields and common credential-shaped strings.

    A secret_ref is an opaque identifier resolved by a trusted boundary.
    This function intentionally does not resolve it or contact a secret
    manager. It is a cheap, deterministic guard for command, event, audit,
    artifact, and diagnostic payloads.
    """

    if isinstance(value, Mapping):
        for raw_key, item in value.items():
            key = str(raw_key)
            child_path = f"{path}.{key}"
            if is_sensitive_key(key) and _normalise_key(key) not in _SAFE_SECRET_KEYS:
                raise DomainError(
                    ErrorCode.FORBIDDEN,
                    "Raw secret fields are not permitted",
                    details={"path": child_path},
                )
            assert_secret_reference_only(item, path=child_path)
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_secret_reference_only(item, path=f"{path}[{index}]")
        return
    if isinstance(value, str) and _looks_like_secret(value):
        raise DomainError(
            ErrorCode.FORBIDDEN,
            "Credential-shaped values are not permitted",
            details={"path": path},
        )


def ensure_contained_path(
    root: str | Path,
    candidate: str | Path,
    *,
    allow_missing: bool = False,
) -> Path:
    """Resolve candidate and require it to stay beneath root.

    Resolution follows symlinks when they exist, so a symlink escape is denied.
    Relative candidates are interpreted from the workspace root.
    """

    root_path = Path(root)
    try:
        root_resolved = root_path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            "Workspace root does not exist",
            details={"root": str(root_path)},
        ) from exc

    candidate_path = Path(candidate)
    if not candidate_path.is_absolute():
        candidate_path = root_resolved / candidate_path
    try:
        resolved = candidate_path.resolve(strict=not allow_missing)
        resolved.relative_to(root_resolved)
    except (FileNotFoundError, ValueError) as exc:
        raise DomainError(
            ErrorCode.FORBIDDEN,
            "Path is outside the workspace root",
            details={"root": str(root_resolved), "candidate": str(candidate)},
        ) from exc
    if not allow_missing and not resolved.exists():
        raise DomainError(
            ErrorCode.NOT_FOUND,
            "Contained path does not exist",
            details={"path": str(resolved)},
        )
    return resolved


@dataclass
class ReplayGuard:
    """In-memory callback replay window for a single process boundary.

    Durable callback deduplication belongs in the transport/store. This guard is
    still useful as a first, fail-closed check before routing an untrusted
    callback and as a deterministic test double.
    """

    window: timedelta = timedelta(minutes=5)
    _seen: dict[str, datetime] = field(default_factory=dict, init=False)

    def claim(self, event_id: str, *, now: datetime | None = None) -> None:
        if not isinstance(event_id, str) or not event_id.strip():
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Callback event ID is required",
            )
        if self.window.total_seconds() <= 0:
            raise ValueError("Replay window must be positive")
        current = (now or datetime.now(UTC)).astimezone(UTC)
        cutoff = current - self.window
        self._seen = {
            key: timestamp
            for key, timestamp in self._seen.items()
            if timestamp > cutoff
        }
        if event_id in self._seen:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Callback replay detected",
                retryable=False,
                details={"event_id": event_id},
            )
        self._seen[event_id] = current
