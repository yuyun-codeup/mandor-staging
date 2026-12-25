"""Fixture-only provider pilot harness and owner handoff.

The provider pilot is deliberately narrower than a provider integration.  It
composes the recorded GitHub boundary with the managed runner pilot and emits
an aggregate handoff that is safe to attach to CI.  No method in this module
resolves credentials, opens a network connection, publishes, or deploys.

The typed manifest is the contract that a later, owner-authorised staging
pilot must satisfy.  A fixture manifest always remains ``HOLD`` and
``publish_authorized`` is always false, even when every synthetic scenario
passes.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from mandor.domain.errors import DomainError, ErrorCode
from mandor.github import (
    FixtureTokenExchange,
    HttpRequest,
    HttpResponse,
    PollingReconciler,
    RecordedHttpTransport,
)
from mandor.policy_gate import (
    Action,
    CheckEvidence,
    GateRequest,
    GateStatus,
    Policy,
    PolicyEvaluator,
    ReviewEvidence,
)
from mandor.recorded_runner_pilot import (
    _REPO_PATH,
    _TOKEN_PATH,
    _binding,
    _run_case,
)
from mandor.security import assert_secret_reference_only

SCHEMA_VERSION = 1
_OPAQUE = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$"
_FORBIDDEN_GATE_WORDS = frozenset({"approved", "authorized", "authorised", "go", "publish"})


class PilotScenario(StrEnum):
    """Stable scenario names in the fixture report."""

    VERIFIED = "verified"
    CALLBACK_REPLAY = "callback_replay"
    UNKNOWN_RECONCILE = "unknown_reconcile"
    TARGET_DRIFT = "target_drift"
    RATE_LIMIT = "rate_limit"
    OUTAGE = "outage"
    SECRET_REFERENCE = "secret_reference"
    MANIFEST_SCOPE = "manifest_scope"
    PUBLISH_GATE = "publish_gate"


def _opaque(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} must be a bounded opaque reference")
    import re

    if re.fullmatch(_OPAQUE, value) is None:
        raise ValueError(f"{field} must be a bounded opaque reference")
    return value


@dataclass(frozen=True)
class PilotManifest:
    """Owner-approved input shape for a provider pilot.

    The fields are intentionally references rather than provider objects.  A
    secret is represented only by a ``secret://`` reference in a trusted
    boundary; this fixture manifest has no secret field and cannot authorize a
    publish.  ``human_gate`` is retained as a visible decision boundary so a
    future handoff cannot silently turn a fixture pass into a release.
    """

    project_id: str
    primary_repository: str
    tracker: str
    runner: str
    reviewed_head: str
    config_revision: str
    authorization_scope: str
    human_gate: str = "HOLD"

    def __post_init__(self) -> None:
        for field_name in (
            "project_id", "primary_repository", "tracker", "runner", "reviewed_head",
            "config_revision", "authorization_scope", "human_gate",
        ):
            value = _opaque(getattr(self, field_name), field_name)
            if field_name == "human_gate" and value.casefold() in _FORBIDDEN_GATE_WORDS:
                raise ValueError("fixture pilot manifests must keep the human gate on HOLD")
            object.__setattr__(self, field_name, value)
        # This checks for credential-shaped strings even if a caller constructs
        # a manifest from a mapping with a surprising field value.
        # ``authorization_scope`` is a policy label, not a credential.  The
        # generic secret guard quite correctly treats a key named
        # ``authorization`` as sensitive, so validate the value under a neutral
        # field name rather than weakening the shared guard.
        assert_secret_reference_only({"scope": self.authorization_scope})

    @classmethod
    def fixture(cls) -> PilotManifest:
        """Return the deterministic, provider-neutral manifest used by CI."""

        return cls(
            project_id="fixture-recorded-project",
            primary_repository="fixture-owner/fixture-repo",
            tracker="github-issue-fixture",
            runner="managed-fixture",
            reviewed_head="a" * 40,
            config_revision="fixture-reviewed-topology",
            authorization_scope="read-dispatch-callback-review",
            human_gate="HOLD",
        )

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PilotManifest:
        """Parse an exact manifest shape and reject unknown or missing fields."""

        if not isinstance(value, Mapping):
            raise TypeError("pilot manifest must be an object")
        required = {
            "project_id", "primary_repository", "tracker", "runner", "reviewed_head",
            "config_revision", "authorization_scope",
        }
        # ``publish_authorized`` is a derived report field.  Accept it only as
        # the literal fixture-safe value so a report can be round-tripped as a
        # manifest without turning the field into an input authority.
        allowed = required | {"human_gate", "publish_authorized"}
        keys = set(value)
        if keys - allowed or required - keys:
            raise ValueError("pilot manifest fields are incomplete or unknown")
        if "publish_authorized" in value and value["publish_authorized"] is not False:
            raise ValueError("fixture pilot manifests cannot authorize publish")
        return cls(
            project_id=value["project_id"],
            primary_repository=value["primary_repository"],
            tracker=value["tracker"],
            runner=value["runner"],
            reviewed_head=value["reviewed_head"],
            config_revision=value["config_revision"],
            authorization_scope=value["authorization_scope"],
            human_gate=value.get("human_gate", "HOLD"),
        )

    @property
    def publish_authorized(self) -> bool:
        """Fixture pilots never carry release authority."""

        return False

    def safe_dict(self) -> dict[str, object]:
        return {
            "project_id": self.project_id,
            "primary_repository": self.primary_repository,
            "tracker": self.tracker,
            "runner": self.runner,
            "reviewed_head": self.reviewed_head,
            "config_revision": self.config_revision,
            "authorization_scope": self.authorization_scope,
            "human_gate": self.human_gate,
            "publish_authorized": False,
        }


_OWNER_FIELDS = (
    "commit_sha",
    "workflow_run_id",
    "environment",
    "operator",
    "independent_reviewer",
    "config_revision",
    "exact_commands_digest",
    "evidence_digest",
    "audit_ids",
    "expected_observed_states",
    "recovery_result",
    "rollback_path",
    "blockers_and_residual_risk",
    "stop_resume_condition",
)


class FixturePilotError(RuntimeError):
    """A deterministic fixture invariant failed."""


def _provider_failure(status: int, *, retry_after: str | None = None) -> dict[str, object]:
    """Exercise provider error mapping without leaking endpoint or payload data."""

    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    transport = RecordedHttpTransport({
        ("GET", _REPO_PATH): HttpResponse(status, headers=headers),
    })
    outcome = PollingReconciler(transport).reconcile(HttpRequest("GET", _REPO_PATH))
    expected = (
        ErrorCode.PROVIDER_RATE_LIMITED.value if status == 429
        else ErrorCode.PROVIDER_UNAVAILABLE.value
    )
    if outcome.state != "degraded" or outcome.error_code != expected:
        raise FixturePilotError("provider_failure_mapping")
    if status == 429 and outcome.retry_after_seconds != 17:
        raise FixturePilotError("rate_limit_backoff")
    return {
        "status": "passed", "state": "degraded", "error_code": outcome.error_code,
        "retry_after_seconds": outcome.retry_after_seconds, "retries": 0,
    }


def _secret_reference_case() -> dict[str, object]:
    """Prove a recorded token response containing raw credentials is denied."""

    transport = RecordedHttpTransport({
        ("POST", _TOKEN_PATH): HttpResponse(
            201, body={"access_token": "raw-fixture-token", "expires_at": "2030-01-02T00:00:00Z"},
        ),
    })
    try:
        FixtureTokenExchange(transport, _binding()).exchange()
    except DomainError as error:
        if error.code is not ErrorCode.FORBIDDEN:
            raise FixturePilotError("secret_reference_guard") from error
    else:
        raise FixturePilotError("secret_reference_guard")
    # The output intentionally contains no token, body, or URL.
    return {"status": "passed", "state": "blocked", "reason_code": "raw_credential_rejected"}


def _manifest_scope_case() -> dict[str, object]:
    try:
        PilotManifest.fixture().__class__(
            project_id="fixture-project",
            primary_repository="fixture-owner/fixture-repo",
            tracker="github-issue-fixture",
            runner="managed-fixture",
            reviewed_head="a" * 40,
            config_revision="fixture-revision",
            authorization_scope="token=raw-fixture-secret",
        )
    except (DomainError, ValueError):
        return {"status": "passed", "state": "blocked", "reason_code": "raw_scope_rejected"}
    raise FixturePilotError("manifest_scope_guard")


def _publish_gate_case() -> dict[str, object]:
    """Run the local policy evaluator; never invoke a publisher or SCM write."""

    completed = "2030-01-01T00:00:00Z"
    expires = "2030-01-01T00:30:00Z"
    as_of = "2030-01-01T00:05:00Z"
    common = {
        "request_id": "fixture-pilot-publish",
        "action": Action.PUBLISH,
        "reviewed_head": "a" * 40,
        "observed_head": "a" * 40,
        "reviewed_target": "b" * 40,
        "observed_target": "b" * 40,
        "checks": (CheckEvidence("a" * 40, "1", True, completed, expires),),
        "review": ReviewEvidence("fixture-author", "fixture-reviewer"),
        "capabilities": frozenset({"publisher.publish", "reviewed_head_pin"}),
        "as_of": as_of,
        "approval": None,
        "simulate": True,
    }
    emergency = PolicyEvaluator().evaluate(
        GateRequest(
            policy=Policy("fixture-project", "fixture-repo", "publish", emergency_brake=True),
            **common,
        )
    )
    if emergency.status is not GateStatus.HOLD or emergency.publish_authorized:
        raise FixturePilotError("publish_gate_emergency_brake")
    approval_required = PolicyEvaluator().evaluate(
        GateRequest(
            policy=Policy(
                "fixture-project", "fixture-repo", "publish",
                mode="optional_dry_run", emergency_brake=False,
            ),
            **common,
        )
    )
    if approval_required.status is not GateStatus.APPROVAL_REQUIRED:
        raise FixturePilotError("publish_gate_missing_approval")
    return {
        "status": "passed", "state": emergency.status.value,
        "reason_code": emergency.reason.value,
        "approval_required": True, "publish_authorized": False,
    }


@dataclass(frozen=True)
class FixtureProviderPilot:
    """Deterministic provider/runner orchestration over recorded fixtures."""

    manifest: PilotManifest = field(default_factory=PilotManifest.fixture)

    def run(self) -> dict[str, object]:
        """Execute all bounded scenarios and return a safe owner handoff."""

        with TemporaryDirectory(prefix="mandor-provider-pilot-") as directory:
            verified = _run_case(Path(directory) / "verified.sqlite", "verified")
            drift = _run_case(Path(directory) / "drift.sqlite", "target_drift")
        if verified.get("state") != "reconciled" or verified.get("accepted_launches") != 1:
            raise FixturePilotError("verified_pilot")
        if drift != {
            "state": "blocked", "reason_code": "target_drift", "attempts": 0,
            "accepted_launches": 0,
        }:
            raise FixturePilotError("target_drift_guard")

        results: dict[str, dict[str, object]] = {
            PilotScenario.VERIFIED.value: {
                "status": "passed", "state": verified["state"],
                "attempts": verified["attempts"],
                "accepted_launches": verified["accepted_launches"],
                "recorded_reads": verified["recorded_reads"],
            },
            PilotScenario.CALLBACK_REPLAY.value: {
                "status": "passed", "replayed_delivery": True,
                "unique_deliveries": verified["unique_deliveries"],
            },
            PilotScenario.UNKNOWN_RECONCILE.value: {
                "status": "passed", "initial_state": verified["ambiguous_state"],
                "final_state": verified["final_state"], "blind_retry": False,
            },
            PilotScenario.TARGET_DRIFT.value: {
                "status": "passed", "state": drift["state"],
                "reason_code": drift["reason_code"],
            },
            PilotScenario.RATE_LIMIT.value: _provider_failure(429, retry_after="17"),
            PilotScenario.OUTAGE.value: _provider_failure(503),
            PilotScenario.SECRET_REFERENCE.value: _secret_reference_case(),
            PilotScenario.MANIFEST_SCOPE.value: _manifest_scope_case(),
            PilotScenario.PUBLISH_GATE.value: _publish_gate_case(),
        }
        if any(result.get("status") != "passed" for result in results.values()):
            raise FixturePilotError("pilot_scenario_failed")
        return {
            "schema_version": SCHEMA_VERSION,
            "evidence": "synthetic-only",
            "manifest": self.manifest.safe_dict(),
            "results": results,
            "owner_handoff_required_fields": list(_OWNER_FIELDS),
            "external_hold": ["#12", "#13", "#36", "#53"],
            "external_effects": False,
            "release_decision": "HOLD",
            "publish_authorized": False,
        }


def add_parser(commands: Any) -> None:
    """Register the public CLI command without evaluating a fixture."""

    parser = commands.add_parser(
        "provider-pilot",
        help="run the recorded provider pilot fixture",
        description=(
            "Run provider-neutral GitHub and managed-runner fixtures. "
            "No network, credentials, publish, or staging side effects occur."
        ),
        allow_abbrev=False,
    )
    parser.set_defaults(provider_pilot_command=True)


def run(args: Any) -> int:
    """Run the command registered by :func:`add_parser`."""

    del args
    try:
        print(json.dumps(run_pilot(), sort_keys=True))
    except Exception:  # noqa: BLE001 - keep fixture diagnostics out of the handoff
        print(json.dumps({
            "schema_version": SCHEMA_VERSION, "evidence": "synthetic-only",
            "error": "provider_pilot_failed", "release_decision": "HOLD",
            "publish_authorized": False,
        }))
        return 1
    return 0


def run_pilot() -> dict[str, object]:
    """Run the default deterministic fixture pilot."""

    return FixtureProviderPilot().run()


def main() -> int:
    if sys.argv[1:]:
        print("This provider pilot takes no arguments.", file=sys.stderr)
        return 2
    return run(None)


if __name__ == "__main__":
    raise SystemExit(main())
