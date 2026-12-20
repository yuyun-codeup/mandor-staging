"""Conservative redaction for event, audit, and artifact metadata payloads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_REDACTED = "***REDACTED***"
_SENSITIVE_MARKERS = (
    "token",
    "secret",
    "password",
    "credential",
    "private_key",
    "authorization",
)


def redact(value: Any) -> Any:
    """Return a recursively redacted JSON-compatible copy of a payload."""

    if isinstance(value, Mapping):
        return {
            str(key): _REDACTED if _is_sensitive_key(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    return value


def _is_sensitive_key(key: str) -> bool:
    lowered = key.casefold()
    return any(marker in lowered for marker in _SENSITIVE_MARKERS)
