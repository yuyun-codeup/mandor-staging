"""Provider-neutral GitHub App and SCM boundary.

This module intentionally contains no network client, credential resolver, JWT
implementation, or canonical-domain provider types. It accepts recorded HTTP
fixtures so boundary policy can be tested without live GitHub or secret values.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import urlparse

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability.redaction import redact

_SECRET_REFERENCE = re.compile(r"^[A-Za-z][A-Za-z0-9._:/-]{1,127}$")
_REPOSITORY_NAME = re.compile(r"^[^/\s]+/[^/\s]+$")
_BRANCH_NAME = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")


class Capability(StrEnum):
    """Capabilities exposed by a provider adapter boundary."""

    TRACKER_READ = "tracker.read"
    SCM_READ = "scm.read"
    SCM_WRITE = "scm.write"
    SCM_MERGE = "scm.merge"
    TRACKER_WRITE = "tracker.write"
    REVIEWED_HEAD_PIN = "scm.reviewed_head_pin"


@dataclass(frozen=True)
class SecretRef:
    """Opaque reference to secret material held outside the application."""

    name: str
    revision: str | None = None

    def __post_init__(self) -> None:
        if not _SECRET_REFERENCE.fullmatch(self.name):
            raise ValueError("secret reference must be an opaque identifier")
        if self.revision is not None and not _SECRET_REFERENCE.fullmatch(self.revision):
            raise ValueError("secret revision must be an opaque identifier")

    def safe_dict(self) -> dict[str, str]:
        result = {"secret_ref": self.name}
        if self.revision is not None:
            result["secret_revision"] = self.revision
        return result


@dataclass(frozen=True)
class TokenRef:
    """Opaque installation-token reference; the token value never enters this object."""

    secret_ref: SecretRef
    expires_at: datetime

    def __post_init__(self) -> None:
        if self.expires_at.tzinfo is None:
            raise ValueError("token expiry must be timezone-aware")

    def safe_dict(self) -> dict[str, Any]:
        return {**self.secret_ref.safe_dict(), "expires_at": self.expires_at.astimezone(UTC).isoformat()}


@dataclass(frozen=True)
class RepositoryBinding:
    """Allowlisted repository identity bound to one GitHub installation."""

    installation_id: int
    repository_id: int
    full_name: str
    default_branch: str = "main"

    def __post_init__(self) -> None:
        if self.installation_id < 1 or self.repository_id < 1:
            raise ValueError("installation and repository IDs must be positive")
        if not _REPOSITORY_NAME.fullmatch(self.full_name):
            raise ValueError("full_name must use owner/name form")
        if not _BRANCH_NAME.fullmatch(self.default_branch):
            raise ValueError("default_branch is invalid")


@dataclass(frozen=True)
class InstallationBinding:
    """Installation and repository allowlist without provider data in the domain."""

    app_id: int
    installation_id: int
    private_key_ref: SecretRef
    repositories: tuple[RepositoryBinding, ...]

    def __post_init__(self) -> None:
        if self.app_id < 1 or self.installation_id < 1:
            raise ValueError("app and installation IDs must be positive")
        if not self.repositories:
            raise ValueError("at least one repository must be allowlisted")
        names: set[str] = set()
        for repository in self.repositories:
            if repository.installation_id != self.installation_id:
                raise ValueError("repository binding belongs to another installation")
            if repository.full_name in names:
                raise ValueError("repository allowlist contains a duplicate")
            names.add(repository.full_name)

    def require_repository(self, full_name: str, repository_id: int | None = None) -> RepositoryBinding:
        repository = next(
            (item for item in self.repositories if item.full_name == full_name),
            None,
        )
        if repository is None:
            raise DomainError(
                ErrorCode.FORBIDDEN,
                "Repository is not in the installation allowlist",
                details={"repository": full_name},
            )
        if repository_id is not None and repository.repository_id != repository_id:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Allowlisted repository identity drifted",
                details={"repository": full_name},
            )
        return repository


@dataclass(frozen=True)
class HttpRequest:
    """A recorded request description; it is never sent to a live network."""

    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    body: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        method = self.method.upper()
        parsed = urlparse(self.url)
        if method not in {"GET", "POST", "PATCH", "PUT"}:
            raise ValueError("unsupported HTTP method")
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("provider URL must use HTTPS")
        object.__setattr__(self, "method", method)
        object.__setattr__(self, "headers", dict(self.headers))
        object.__setattr__(self, "body", dict(self.body))

    def safe_dict(self) -> dict[str, Any]:
        return redact(
            {
                "method": self.method,
                "url": self.url,
                "headers": dict(self.headers),
                "body": dict(self.body),
            }
        )


@dataclass(frozen=True)
class HttpResponse:
    """A recorded provider response with no implicit network behavior."""

    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 100 <= self.status <= 599:
            raise ValueError("HTTP status must be between 100 and 599")
        object.__setattr__(self, "headers", dict(self.headers))
        object.__setattr__(self, "body", dict(self.body))

    def safe_dict(self) -> dict[str, Any]:
        return redact(
            {"status": self.status, "headers": dict(self.headers), "body": dict(self.body)}
        )


class RecordedHttpTransport:
    """Fixture-only transport that fails closed when a fixture is absent."""

    def __init__(
        self,
        fixtures: Mapping[tuple[str, str], HttpResponse],
    ) -> None:
        self._fixtures = {
            (method.upper(), url): response for (method, url), response in fixtures.items()
        }
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        key = (request.method, request.url)
        response = self._fixtures.get(key)
        if response is None:
            raise DomainError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "No recorded provider fixture exists for this request",
                retryable=True,
                details={"method": request.method, "url": request.url},
            )
        self.requests.append(request)
        return response


class TokenExchange(Protocol):
    """Secret-reference-only installation token exchange boundary."""

    def exchange(self) -> TokenRef:
        ...


def _retry_after(headers: Mapping[str, str]) -> int | None:
    for key, value in headers.items():
        if key.casefold() != "retry-after":
            continue
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            return None
        return max(0, min(seconds, 86_400))
    return None


def _ensure_success(response: HttpResponse) -> None:
    status = response.status
    if 200 <= status < 300:
        return
    details: dict[str, Any] = {"status": status}
    retry_after = _retry_after(response.headers)
    if retry_after is not None:
        details["retry_after_seconds"] = retry_after
    if status == 401 or status == 403:
        raise DomainError(
            ErrorCode.PROVIDER_AUTH_FAILED,
            "Provider authentication or authorization failed",
            details=details,
        )
    if status == 404:
        raise DomainError(ErrorCode.NOT_FOUND, "Provider resource was not found", details=details)
    if status == 409 or 422 == status:
        raise DomainError(ErrorCode.CONFLICT, "Provider rejected the requested state", details=details)
    if status == 429:
        raise DomainError(
            ErrorCode.PROVIDER_RATE_LIMITED,
            "Provider rate limit was reached",
            retryable=True,
            details=details,
        )
    raise DomainError(
        ErrorCode.PROVIDER_UNAVAILABLE,
        "Provider request failed",
        retryable=status >= 500,
        details=details,
    )


class FixtureTokenExchange:
    """Token exchange using a recorded response and only opaque references."""

    def __init__(
        self,
        transport: RecordedHttpTransport,
        binding: InstallationBinding,
        *,
        base_url: str = "https://fixtures.github.test",
    ) -> None:
        self.transport = transport
        self.binding = binding
        self.base_url = base_url.rstrip("/")

    def exchange(self) -> TokenRef:
        request = HttpRequest(
            "POST",
            f"{self.base_url}/app/installations/{self.binding.installation_id}/access_tokens",
            headers={
                "X-App-Id": str(self.binding.app_id),
                "X-Private-Key-Ref": self.binding.private_key_ref.name,
            },
        )
        response = self.transport.send(request)
        _ensure_success(response)
        body = response.body
        forbidden_keys = {"token", "access_token", "jwt", "private_key", "private_key_pem"}
        body_keys = {
            re.sub(r"[^a-z0-9]+", "_", str(key).casefold()).strip("_")
            for key in body
        }
        if forbidden_keys.intersection(body_keys):
            raise DomainError(
                ErrorCode.FORBIDDEN,
                "Provider response contains raw credential material",
            )
        raw_ref = body.get("token_ref", body.get("secret_ref"))
        expiry = body.get("expires_at")
        if not isinstance(raw_ref, str) or not isinstance(expiry, str):
            raise DomainError(
                ErrorCode.PROVIDER_AUTH_FAILED,
                "Provider token exchange did not return a secret reference",
            )
        try:
            expires_at = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
            token_ref = SecretRef(raw_ref)
        except (TypeError, ValueError) as error:
            raise DomainError(
                ErrorCode.PROVIDER_AUTH_FAILED,
                "Provider token exchange returned an invalid reference",
            ) from error
        return TokenRef(token_ref, expires_at)


class TrackerClient:
    """Read-only tracker capability, deliberately separate from SCM mutation."""

    capabilities = frozenset({Capability.TRACKER_READ})

    def __init__(
        self,
        transport: RecordedHttpTransport,
        binding: InstallationBinding,
        token: TokenRef,
        *,
        base_url: str = "https://fixtures.github.test",
    ) -> None:
        self.transport = transport
        self.binding = binding
        self.token = token
        self.base_url = base_url.rstrip("/")

    def get_issue(self, repository: str, issue_number: int) -> Mapping[str, Any]:
        self.binding.require_repository(repository)
        if issue_number < 1:
            raise ValueError("issue_number must be positive")
        request = HttpRequest(
            "GET",
            f"{self.base_url}/repos/{repository}/issues/{issue_number}",
            headers={"X-Installation-Token-Ref": self.token.secret_ref.name},
        )
        response = self.transport.send(request)
        _ensure_success(response)
        return redact(dict(response.body))


class ReviewedHeadPin:
    """Immutable reviewed-head evidence required before a publish strategy."""

    def __init__(self, repository: str, ref: str, reviewed_head: str) -> None:
        if not reviewed_head.strip():
            raise ValueError("reviewed_head is required")
        self.repository = repository
        self.ref = ref
        self.reviewed_head = reviewed_head

    def assert_target(self, observed_head: str) -> None:
        if observed_head != self.reviewed_head:
            raise DomainError(
                ErrorCode.TARGET_DRIFT,
                "SCM target head differs from reviewed head",
                details={"repository": self.repository, "ref": self.ref},
            )

    def safe_dict(self) -> dict[str, str]:
        return {
            "repository": self.repository,
            "ref": self.ref,
            "reviewed_head": self.reviewed_head,
        }


class ScmClient:
    """Read-only SCM boundary with reviewed-head pinning and no side effects."""

    capabilities = frozenset({Capability.SCM_READ, Capability.REVIEWED_HEAD_PIN})

    def __init__(
        self,
        transport: RecordedHttpTransport,
        binding: InstallationBinding,
        token: TokenRef,
        *,
        base_url: str = "https://fixtures.github.test",
    ) -> None:
        self.transport = transport
        self.binding = binding
        self.token = token
        self.base_url = base_url.rstrip("/")

    def get_ref(self, repository: str, ref: str) -> str:
        self.binding.require_repository(repository)
        if not _BRANCH_NAME.fullmatch(ref):
            raise ValueError("ref is invalid")
        request = HttpRequest(
            "GET",
            f"{self.base_url}/repos/{repository}/git/ref/heads/{ref}",
            headers={"X-Installation-Token-Ref": self.token.secret_ref.name},
        )
        response = self.transport.send(request)
        _ensure_success(response)
        sha = response.body.get("sha")
        if not isinstance(sha, str) or not sha:
            raise DomainError(ErrorCode.PROVIDER_UNAVAILABLE, "SCM response has no head SHA")
        return sha

    def pin_reviewed_head(self, repository: str, ref: str, reviewed_head: str) -> ReviewedHeadPin:
        self.binding.require_repository(repository)
        pin = ReviewedHeadPin(repository, ref, reviewed_head)
        pin.assert_target(self.get_ref(repository, ref))
        return pin


class WebhookSignatureVerifier(Protocol):
    """Verifier abstraction; secret material remains in a secret manager."""

    def verify(self, payload: bytes, signature: str, secret_ref: SecretRef) -> bool:
        ...


class FixtureWebhookSignatureVerifier:
    """Deterministic verifier keyed by fixture signature values, not secrets."""

    def __init__(self, valid_signatures: Mapping[str, bool]) -> None:
        self._valid_signatures = dict(valid_signatures)

    def verify(self, payload: bytes, signature: str, secret_ref: SecretRef) -> bool:
        del payload, secret_ref
        return signature.startswith("sha256=") and self._valid_signatures.get(signature, False)


@dataclass
class WebhookGuard:
    """Signature, scope, expiry, and delivery-id dedupe gate."""

    verifier: WebhookSignatureVerifier
    replay_window: timedelta = timedelta(minutes=10)
    _deliveries: dict[str, tuple[datetime, str, str]] = field(default_factory=dict, init=False)

    def accept(
        self,
        *,
        delivery_id: str,
        project_id: str,
        attempt_id: str,
        payload: bytes,
        signature: str,
        secret_ref: SecretRef,
        issued_at: datetime,
        now: datetime | None = None,
    ) -> None:
        if not delivery_id.strip() or not project_id.strip() or not attempt_id.strip():
            raise DomainError(ErrorCode.INVALID_REQUEST, "Webhook delivery scope is required")
        if self.replay_window.total_seconds() <= 0:
            raise ValueError("replay_window must be positive")
        if issued_at.tzinfo is None:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Webhook issued_at must be timezone-aware",
            )
        if now is not None and now.tzinfo is None:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Webhook now must be timezone-aware",
            )
        current = (now or datetime.now(UTC)).astimezone(UTC)
        issued = issued_at.astimezone(UTC)
        if abs((current - issued).total_seconds()) > self.replay_window.total_seconds():
            raise DomainError(
                ErrorCode.CONFLICT,
                "Webhook delivery is outside the replay window",
                details={"delivery_id": delivery_id},
            )
        if not self.verifier.verify(payload, signature, secret_ref):
            raise DomainError(
                ErrorCode.FORBIDDEN,
                "Webhook signature verification failed",
                details={"delivery_id": delivery_id},
            )
        cutoff = current - self.replay_window
        self._deliveries = {
            key: value for key, value in self._deliveries.items() if value[0] > cutoff
        }
        previous = self._deliveries.get(delivery_id)
        if previous is not None:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Webhook delivery was already processed",
                details={"delivery_id": delivery_id},
            )
        self._deliveries[delivery_id] = (current, project_id, attempt_id)


@dataclass(frozen=True)
class PollOutcome:
    """Safe polling result with degraded status and retry metadata."""

    state: str
    error_code: str | None = None
    retry_after_seconds: int | None = None
    item: Mapping[str, Any] | None = None


class PollingReconciler:
    """Poll only through recorded HTTP and map failures to stable errors."""

    def __init__(self, transport: RecordedHttpTransport) -> None:
        self.transport = transport

    def reconcile(self, request: HttpRequest) -> PollOutcome:
        try:
            response = self.transport.send(request)
            _ensure_success(response)
        except DomainError as error:
            retry_after = error.details.get("retry_after_seconds")
            return PollOutcome(
                state="degraded",
                error_code=str(getattr(error.code, "value", error.code)),
                retry_after_seconds=retry_after if isinstance(retry_after, int) else None,
            )
        return PollOutcome(state="healthy", item=redact(dict(response.body)))


@dataclass(frozen=True)
class GitHubAppBoundary:
    """Composed provider boundary with explicit tracker/SCM capability separation."""

    binding: InstallationBinding
    tracker: TrackerClient
    scm: ScmClient

    def __post_init__(self) -> None:
        if self.tracker.binding != self.binding or self.scm.binding != self.binding:
            raise ValueError("tracker and SCM bindings must share the same installation")

    def capabilities(self) -> frozenset[Capability]:
        return frozenset(self.tracker.capabilities | self.scm.capabilities)

    def require_capability(self, capability: Capability) -> None:
        if capability not in self.capabilities():
            raise DomainError(
                ErrorCode.MISSING_CAPABILITY,
                "Provider capability is not enabled",
                details={"capability": capability.value},
            )
