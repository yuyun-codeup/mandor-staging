"""Conservative redaction for event, audit, and artifact metadata payloads."""

from __future__ import annotations

import re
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
    "api_key",
    "access_key",
    "client_secret",
    "cookie",
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(token|secret|password|api[_ -]?key|private[_ -]?key)"
    r"(\s*[:=]\s*)[^\s,;]+"
)
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def _normalise_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", key.casefold()).strip("_")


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
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _is_sensitive_key(key: str) -> bool:
    normalised = _normalise_key(key)
    return any(marker in normalised for marker in _SENSITIVE_MARKERS)


def _redact_text(value: str) -> str:
    if _PRIVATE_KEY_RE.search(value):
        return _REDACTED
    value = _BEARER_RE.sub("Bearer " + _REDACTED, value)
    return _ASSIGNMENT_RE.sub(
        lambda match: f"{match.group(1)}{match.group(2)}{_REDACTED}",
        value,
    )
