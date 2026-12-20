"""Provider-neutral runner contracts and capability selection.

The contracts carry only opaque identifiers and process lifecycle data. Workflow
state, tracker mutations, publish credentials, and provider-specific payloads
remain outside this package.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Protocol

from mandor_lab.domain.errors import DomainError, ErrorCode


class RunnerCapability(StrEnum):
    """Capabilities that a runner may explicitly advertise."""

    LAUNCH = "launch"
    STATUS = "status"
    CANCEL = "cancel"
    RESUME = "resume"
    CALLBACK = "callback"
    HEARTBEAT = "heartbeat"


class RunnerState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    UNKNOWN = "unknown"
    RECONCILING = "reconciling"


@dataclass(frozen=True)
class CapabilityManifest:
    """Fail-closed runner capability and health declaration."""

    runner_id: str
    api_version: str
    capabilities: frozenset[RunnerCapability]
    healthy: bool = True
    account_ref: str | None = None
    retention_policy: str | None = None

    def __post_init__(self) -> None:
        if not self.runner_id.strip() or not self.api_version.strip():
            raise ValueError("runner_id and api_version are required")
        if self.account_ref is not None and not self.account_ref.strip():
            raise ValueError("account_ref must be non-empty when provided")
        if self.retention_policy is not None and not self.retention_policy.strip():
            raise ValueError("retention_policy must be non-empty when provided")

    def supports(self, required: Iterable[RunnerCapability]) -> bool:
        return set(required).issubset(self.capabilities)

    def require(self, required: Iterable[RunnerCapability]) -> None:
        if not self.healthy:
            raise DomainError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Runner capability manifest is unhealthy",
                retryable=True,
                details={"runner_id": self.runner_id},
            )
        missing = sorted(
            capability.value
            for capability in set(required)
            if capability not in self.capabilities
        )
        if missing:
            raise DomainError(
                ErrorCode.MISSING_CAPABILITY,
                "Runner capability manifest is incomplete",
                details={"runner_id": self.runner_id, "missing": missing},
            )

    def safe_dict(self) -> dict[str, object]:
        return {
            "runner_id": self.runner_id,
            "api_version": self.api_version,
            "capabilities": sorted(item.value for item in self.capabilities),
            "healthy": self.healthy,
            "account_ref": self.account_ref,
            "retention_policy": self.retention_policy,
        }


class RunnerContract(Protocol):
    """Minimal lifecycle boundary implemented by managed and external runners."""

    manifest: CapabilityManifest

    def launch(self, request: RunnerRequest) -> LaunchResult:
        ...

    def status(self, handle: str) -> ProcessStatus:
        ...

    def cancel(self, handle: str) -> ProcessStatus:
        ...

    def resume(self, handle: str) -> ProcessStatus:
        ...

    def heartbeat(self, handle: str) -> ProcessStatus:
        ...

    def callback(self, event: CallbackEvent) -> ProcessStatus:
        ...


@dataclass(frozen=True)
class RunnerRequest:
    """Provider-neutral launch input with no environment or credential fields."""

    attempt_id: str
    idempotency_key: str
    command: tuple[str, ...]
    timeout: timedelta = timedelta(minutes=5)
    heartbeat_timeout: timedelta = timedelta(seconds=30)
    account_ref: str = "local"
    retention_acknowledged: bool = True
    metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.attempt_id.strip() or not self.idempotency_key.strip():
            raise ValueError("attempt_id and idempotency_key are required")
        if not self.command or any(not item.strip() for item in self.command):
            raise ValueError("command must contain non-empty arguments")
        if self.timeout.total_seconds() <= 0:
            raise ValueError("timeout must be positive")
        if self.heartbeat_timeout.total_seconds() <= 0:
            raise ValueError("heartbeat_timeout must be positive")
        if not self.account_ref.strip():
            raise ValueError("account_ref must be non-empty")
        if not self.retention_acknowledged:
            raise DomainError(
                ErrorCode.POLICY_FAILED,
                "Runner retention acknowledgement is required",
            )
        object.__setattr__(self, "command", tuple(self.command))
        object.__setattr__(self, "metadata", dict(self.metadata))


@dataclass(frozen=True)
class LaunchResult:
    """Provider-neutral launch result; external handle is opaque."""

    attempt_id: str
    external_handle: str
    state: RunnerState
    replayed: bool = False


@dataclass(frozen=True)
class ProcessStatus:
    """Safe lifecycle status without provider-specific fields."""

    attempt_id: str
    external_handle: str
    state: RunnerState
    heartbeat_at: str
    deadline_at: str
    exit_code: int | None = None
    replayed: bool = False

    def safe_dict(self) -> dict[str, object]:
        return {
            "attempt_id": self.attempt_id,
            "external_handle": self.external_handle,
            "state": self.state.value,
            "heartbeat_at": self.heartbeat_at,
            "deadline_at": self.deadline_at,
            "exit_code": self.exit_code,
            "replayed": self.replayed,
        }


@dataclass(frozen=True)
class CallbackEvent:
    """Provider-neutral callback event after transport verification."""

    attempt_id: str
    external_handle: str
    state: RunnerState
    delivery_id: str
    occurred_at: str
    exit_code: int | None = None


@dataclass(frozen=True)
class RunnerSelection:
    """The selected primary or explicitly configured fallback runner."""

    runner: RunnerContract
    used_fallback: bool


def select_runner(
    primary: RunnerContract,
    required: Iterable[RunnerCapability],
    *,
    fallback: RunnerContract | None = None,
) -> RunnerSelection:
    """Choose a healthy capable runner, or fail closed.

    A fallback is never inferred. It must be supplied explicitly and must
    advertise the full required capability set.
    """

    required_set = frozenset(required)
    if primary.manifest.healthy and primary.manifest.supports(required_set):
        return RunnerSelection(primary, False)
    if fallback is not None and fallback.manifest.healthy and fallback.manifest.supports(required_set):
        return RunnerSelection(fallback, True)
    if not primary.manifest.healthy:
        raise DomainError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Primary runner is unhealthy and no capable fallback is available",
            retryable=True,
            details={"runner_id": primary.manifest.runner_id},
        )
    missing = sorted(
        item.value for item in required_set if item not in primary.manifest.capabilities
    )
    raise DomainError(
        ErrorCode.MISSING_CAPABILITY,
        "No runner advertises the required capabilities",
        details={"runner_id": primary.manifest.runner_id, "missing": missing},
    )


def map_provider_error(
    status: int,
    *,
    retry_after_seconds: int | None = None,
) -> DomainError:
    """Map an adapter/provider status to a stable, safe domain error."""

    details: dict[str, object] = {"status": status}
    if retry_after_seconds is not None:
        details["retry_after_seconds"] = max(0, min(retry_after_seconds, 86_400))
    if status in {401, 403}:
        return DomainError(ErrorCode.PROVIDER_AUTH_FAILED, "Runner authentication failed", details=details)
    if status == 404:
        return DomainError(ErrorCode.NOT_FOUND, "Runner resource was not found", details=details)
    if status == 409:
        return DomainError(ErrorCode.CONFLICT, "Runner request conflicts with provider state", details=details)
    if status == 429:
        return DomainError(
            ErrorCode.PROVIDER_RATE_LIMITED,
            "Runner provider rate limit was reached",
            retryable=True,
            details=details,
        )
    return DomainError(
        ErrorCode.PROVIDER_UNAVAILABLE,
        "Runner provider is unavailable",
        retryable=status >= 500,
        details=details,
    )
