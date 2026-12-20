"""Stable domain errors used by command handlers and adapters."""

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    CONFIG_CONFLICT = "config_conflict"
    INVALID_TRANSITION = "invalid_transition"
    STALE_ATTEMPT = "stale_attempt"
    LEASE_LOST = "lease_lost"
    MISSING_CAPABILITY = "missing_capability"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_RATE_LIMITED = "provider_rate_limited"
    PROVIDER_AUTH_FAILED = "provider_auth_failed"
    AMBIGUOUS_REQUEST = "ambiguous_request"
    POLICY_FAILED = "policy_failed"
    ARTIFACT_MISSING = "artifact_missing"
    TARGET_DRIFT = "target_drift"


class DomainError(Exception):
    """An error with stable machine-readable semantics."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}
