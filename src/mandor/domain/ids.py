"""Opaque identifier helpers for the canonical domain."""

from __future__ import annotations

import re
from uuid import uuid4

_PREFIX_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def new_id(prefix: str) -> str:
    """Create an opaque identifier with a validated domain prefix."""
    if not _PREFIX_PATTERN.fullmatch(prefix):
        raise ValueError("invalid identifier prefix")
    return f"{prefix}_{uuid4().hex}"


def require_opaque_id(value: str) -> str:
    """Validate that a persisted identifier is non-empty and opaque."""
    if not value or not isinstance(value, str) or any(char.isspace() for char in value):
        raise ValueError("identifier must be a non-empty opaque string")
    return value
