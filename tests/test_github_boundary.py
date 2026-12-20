"""Recorded-fixture tests for the GitHub App and SCM boundary."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.github import (
    Capability,
    FixtureTokenExchange,
    FixtureWebhookSignatureVerifier,
    GitHubAppBoundary,
    HttpRequest,
    HttpResponse,
    InstallationBinding,
    PollingReconciler,
    RecordedHttpTransport,
    RepositoryBinding,
    ScmClient,
    SecretRef,
    TrackerClient,
    TokenRef,
    WebhookGuard,
)


def _binding() -> InstallationBinding:
    return InstallationBinding(
        app_id=42,
        installation_id=7,
        private_key_ref=SecretRef("secret://github/app/private-key", "revision-1"),
        repositories=(
            RepositoryBinding(7, 1001, "acme/mandor", "main"),
        ),
    )


def _token() -> TokenRef:
    return TokenRef(
        SecretRef("secret://github/install/7/token", "revision-2"),
        datetime(2027, 1, 1, tzinfo=UTC),
    )


def test_installation_allowlist_and_repository_drift_fail_closed() -> None:
    binding = _binding()
    assert binding.require_repository("acme/mandor", 1001).default_branch == "main"

    with pytest.raises(DomainError) as denied:
        binding.require_repository("acme/other")
    assert denied.value.code is ErrorCode.FORBIDDEN

    with pytest.raises(DomainError) as drift:
        binding.require_repository("acme/mandor", 9999)
    assert drift.value.code is ErrorCode.CONFLICT


def test_fixture_token_exchange_accepts_only_opaque_reference() -> None:
    binding = _binding()
    url = "https://fixtures.github.test/app/installations/7/access_tokens"
    transport = RecordedHttpTransport(
        {
            ("POST", url): HttpResponse(
                201,
                body={
                    "token_ref": "secret://github/install/7/token",
                    "expires_at": "2027-01-01T00:00:00Z",
                },
            )
        }
    )
    token = FixtureTokenExchange(transport, binding).exchange()
    assert token.secret_ref.name == "secret://github/install/7/token"
    assert transport.requests[0].headers["X-Private-Key-Ref"].startswith("secret://")
    assert transport.requests[0].safe_dict()["headers"]["X-Private-Key-Ref"] == "***REDACTED***"

    raw_transport = RecordedHttpTransport(
        {
            ("POST", url): HttpResponse(
                201,
                body={"token": "raw-token", "expires_at": "2027-01-01T00:00:00Z"},
            )
        }
    )
    with pytest.raises(DomainError) as forbidden:
        FixtureTokenExchange(raw_transport, binding).exchange()
    assert forbidden.value.code is ErrorCode.FORBIDDEN

    case_variant = RecordedHttpTransport(
        {
            ("POST", url): HttpResponse(
                201,
                body={"Access-Token": "raw-token", "expires_at": "2027-01-01T00:00:00Z"},
            )
        }
    )
    with pytest.raises(DomainError) as case_forbidden:
        FixtureTokenExchange(case_variant, binding).exchange()
    assert case_forbidden.value.code is ErrorCode.FORBIDDEN


def test_tracker_and_scm_capabilities_are_separate_and_pin_reviewed_head() -> None:
    binding = _binding()
    token = _token()
    issue_url = "https://fixtures.github.test/repos/acme/mandor/issues/12"
    ref_url = "https://fixtures.github.test/repos/acme/mandor/git/ref/heads/main"
    transport = RecordedHttpTransport(
        {
            ("GET", issue_url): HttpResponse(200, body={"number": 12, "title": "Build"}),
            ("GET", ref_url): HttpResponse(200, body={"sha": "abc123"}),
        }
    )
    tracker = TrackerClient(transport, binding, token)
    scm = ScmClient(transport, binding, token)

    assert tracker.capabilities == frozenset({Capability.TRACKER_READ})
    assert scm.capabilities == frozenset({Capability.SCM_READ, Capability.REVIEWED_HEAD_PIN})
    assert not hasattr(tracker, "get_ref")
    assert not hasattr(tracker, "merge")
    assert tracker.get_issue("acme/mandor", 12)["title"] == "Build"
    assert scm.pin_reviewed_head("acme/mandor", "main", "abc123").reviewed_head == "abc123"

    with pytest.raises(DomainError) as drift:
        scm.pin_reviewed_head("acme/mandor", "main", "different")
    assert drift.value.code is ErrorCode.TARGET_DRIFT

    boundary = GitHubAppBoundary(binding, tracker, scm)
    boundary.require_capability(Capability.TRACKER_READ)
    with pytest.raises(DomainError) as missing:
        boundary.require_capability(Capability.SCM_WRITE)
    assert missing.value.code is ErrorCode.MISSING_CAPABILITY


def test_webhook_signature_scope_expiry_and_delivery_dedupe() -> None:
    secret_ref = SecretRef("secret://github/webhook/mandor")
    verifier = FixtureWebhookSignatureVerifier({"sha256=valid": True})
    guard = WebhookGuard(verifier, replay_window=timedelta(minutes=10))
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    arguments = {
        "delivery_id": "delivery-1",
        "project_id": "project-1",
        "attempt_id": "attempt-1",
        "payload": b'{"action":"completed"}',
        "signature": "sha256=valid",
        "secret_ref": secret_ref,
        "issued_at": now,
        "now": now,
    }
    guard.accept(**arguments)
    with pytest.raises(DomainError) as duplicate:
        guard.accept(**arguments)
    assert duplicate.value.code is ErrorCode.CONFLICT

    with pytest.raises(DomainError) as invalid:
        guard.accept(**{**arguments, "delivery_id": "delivery-2", "signature": "sha256=bad"})
    assert invalid.value.code is ErrorCode.FORBIDDEN

    with pytest.raises(DomainError) as naive:
        guard.accept(**{**arguments, "delivery_id": "delivery-naive", "issued_at": now.replace(tzinfo=None)})
    assert naive.value.code is ErrorCode.INVALID_REQUEST

    with pytest.raises(DomainError) as expired:
        guard.accept(
            **{
                **arguments,
                "delivery_id": "delivery-3",
                "issued_at": now - timedelta(minutes=11),
            }
        )
    assert expired.value.code is ErrorCode.CONFLICT


def test_polling_maps_rate_limit_and_unavailable_to_degraded_outcomes() -> None:
    rate_url = "https://fixtures.github.test/repos/acme/mandor/pulls/12"
    unavailable_url = "https://fixtures.github.test/repos/acme/mandor/checks"
    healthy_url = "https://fixtures.github.test/repos/acme/mandor/health"
    transport = RecordedHttpTransport(
        {
            ("GET", rate_url): HttpResponse(429, headers={"Retry-After": "17"}),
            ("GET", unavailable_url): HttpResponse(503),
            ("GET", healthy_url): HttpResponse(200, body={"state": "ready"}),
        }
    )
    poller = PollingReconciler(transport)

    rate_limited = poller.reconcile(HttpRequest("GET", rate_url))
    assert rate_limited.state == "degraded"
    assert rate_limited.error_code == ErrorCode.PROVIDER_RATE_LIMITED.value
    assert rate_limited.retry_after_seconds == 17

    unavailable = poller.reconcile(HttpRequest("GET", unavailable_url))
    assert unavailable.error_code == ErrorCode.PROVIDER_UNAVAILABLE.value

    healthy = poller.reconcile(HttpRequest("GET", healthy_url))
    assert healthy.state == "healthy"
    assert healthy.item == {"state": "ready"}


def test_missing_fixture_never_falls_back_to_live_network() -> None:
    transport = RecordedHttpTransport({})
    request = HttpRequest("GET", "https://fixtures.github.test/repos/acme/mandor")
    with pytest.raises(DomainError) as unavailable:
        transport.send(request)
    assert unavailable.value.code is ErrorCode.PROVIDER_UNAVAILABLE
