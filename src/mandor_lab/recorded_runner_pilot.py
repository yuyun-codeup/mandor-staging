"""Owner fixture connecting recorded GitHub reads to the existing runner pilot."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.config import ConfigRegistry
from mandor_lab.config_topology import ConfigTopologySnapshot
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.github import (
    Capability,
    FixtureTokenExchange,
    GitHubAppBoundary,
    HttpRequest,
    HttpResponse,
    InstallationBinding,
    RecordedHttpTransport,
    RepositoryBinding,
    ScmClient,
    SecretRef,
    TrackerClient,
)
from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology, TopologyDrift
from mandor_lab.runners.contracts import RunnerCapability, select_runner
from mandor_lab.runners.managed import ManagedProcessRunner
from mandor_lab.runners.pilot import _REQUIRED, _RUNNER_ID, _SourcePin, _run_pilot_at

_BASE = "https://fixtures.github.test"
_PROJECT = "fixture-recorded-project"
_REPOSITORY = "fixture-owner/fixture-repo"
_REPOSITORY_ID = 7001
_ALIAS = "fixture-primary"
_BRANCH = "main"
_REVIEWED = "a" * 40
_ISSUE = 42
_REVISION = "fixture-reviewed-topology"
_TOKEN_REFERENCE = "fixture://github/installation-token"
_TOKEN_PATH = f"{_BASE}/app/installations/7/access_tokens"
_REPO_PATH = f"{_BASE}/repos/{_REPOSITORY}"
_FIXTURE_CLOCK = datetime(2030, 1, 1, tzinfo=UTC)


class _PreflightBlocked(Exception):
    """A fixed, safe fixture preflight reason."""


def _binding() -> InstallationBinding:
    return InstallationBinding(
        app_id=88, installation_id=7, private_key_ref=SecretRef("fixture://github/app-reference"),
        repositories=(RepositoryBinding(7, _REPOSITORY_ID, _REPOSITORY, _BRANCH),),
    )


def _approved_topology():
    registry = ConfigRegistry()
    registry.create_revision(
        project_id=_PROJECT, revision_id=_REVISION, version=1,
        payload={"repository_topology_v1": [
            {"key": _ALIAS, "role": "primary", "ref": _BRANCH, "head": _REVIEWED},
        ]},
    )
    registry.activate(_PROJECT, _REVISION)
    return registry, ConfigTopologySnapshot.capture(registry, _PROJECT)


def _cassette(case: str) -> RecordedHttpTransport:
    token = "fixture://github/unapproved-reference" if case == "token_reference_mismatch" else _TOKEN_REFERENCE
    expiry = "2029-12-30T00:00:00+00:00" if case == "token_reference_expired" else "2030-01-02T00:00:00+00:00"
    return RecordedHttpTransport({
        ("POST", _TOKEN_PATH): HttpResponse(201, body={"token_ref": token, "expires_at": expiry}),
        ("GET", _REPO_PATH): HttpResponse(200, body={
            "id": 9999 if case == "repository_drift" else _REPOSITORY_ID,
            "full_name": _REPOSITORY, "default_branch": _BRANCH,
        }),
        ("GET", f"{_REPO_PATH}/issues/{_ISSUE}"): HttpResponse(200, body={
            "number": _ISSUE, "title": "Synthetic source task",
            "repository_url": f"{_REPO_PATH}/other" if case == "task_scope_drift" else _REPO_PATH,
            "state": "open",
        }),
        ("GET", f"{_REPO_PATH}/git/ref/heads/{_BRANCH}"): HttpResponse(
            200, body={"sha": "b" * 40 if case == "target_drift" else _REVIEWED},
        ),
    })


def _validated_source(
    transport: RecordedHttpTransport, *, enable_pin: bool = True,
) -> tuple[_SourcePin, str]:
    if type(transport) is not RecordedHttpTransport:
        raise _PreflightBlocked("recorded_transport_required")
    binding = _binding()
    registry, approved = _approved_topology()
    declared = approved.topology.repositories[0]
    if (
        approved.topology.project != _PROJECT or len(approved.topology.repositories) != 1
        or declared.key != _ALIAS or declared.role is not RepositoryRole.PRIMARY
    ):
        raise _PreflightBlocked("topology_scope_mismatch")
    try:
        token = FixtureTokenExchange(transport, binding).exchange()
    except (DomainError, TypeError, ValueError):
        raise _PreflightBlocked("token_reference_invalid") from None
    if token.secret_ref != SecretRef(_TOKEN_REFERENCE) or token.expires_at <= _FIXTURE_CLOCK:
        raise _PreflightBlocked("token_reference_invalid")
    tracker, scm = TrackerClient(transport, binding, token), ScmClient(transport, binding, token)
    if not enable_pin:
        scm.capabilities = frozenset({Capability.SCM_READ})
    boundary = GitHubAppBoundary(binding, tracker, scm)
    try:
        for capability in (Capability.TRACKER_READ, Capability.SCM_READ, Capability.REVIEWED_HEAD_PIN):
            boundary.require_capability(capability)
    except DomainError:
        raise _PreflightBlocked("github_capability_missing") from None

    repository = transport.send(HttpRequest("GET", _REPO_PATH))
    repository_id = repository.body.get("id")
    if (
        repository.status != 200 or type(repository_id) is not int
        or repository.body.get("full_name") != _REPOSITORY
        or repository.body.get("default_branch") != declared.ref
    ):
        raise _PreflightBlocked("repository_binding_drift")
    try:
        allowlisted = binding.require_repository(_REPOSITORY, repository_id)
        if allowlisted.default_branch != declared.ref:
            raise _PreflightBlocked("repository_binding_drift")
    except DomainError:
        raise _PreflightBlocked("repository_binding_drift") from None
    issue = boundary.tracker.get_issue(allowlisted.full_name, _ISSUE)
    title = issue.get("title")
    if (
        type(issue.get("number")) is not int or issue["number"] != _ISSUE
        or issue.get("repository_url") != _REPO_PATH or issue.get("state") != "open"
        or type(title) is not str or not title.strip() or len(title) > 120
    ):
        raise _PreflightBlocked("task_scope_mismatch")
    try:
        pin = boundary.scm.pin_reviewed_head(allowlisted.full_name, declared.ref, declared.head)
        observed = ReviewedTopology(
            approved.topology.project, approved.topology.revision,
            (RepositoryPin(declared.key, declared.role, pin.ref, pin.reviewed_head),),
        )
        accepted, = approved.plan_reads(registry, observed)
    except DomainError as error:
        if error.code is ErrorCode.TARGET_DRIFT:
            raise _PreflightBlocked("target_drift") from None
        raise
    except (TopologyDrift, TypeError, ValueError):
        raise _PreflightBlocked("topology_scope_mismatch") from None
    return _SourcePin(
        approved.topology.project, f"fixture-issue-{issue['number']}", sha256(title.encode()).hexdigest(),
        approved.topology.revision, approved.version, allowlisted.repository_id,
        accepted.key, accepted.ref, accepted.head, issue["number"],
    ), title


def _run_case(path: Path, case: str) -> dict[str, object]:
    transport = _cassette(case)
    runner = ManagedProcessRunner(runner_id=_RUNNER_ID)
    if case == "runner_capability_missing":
        runner.manifest = replace(runner.manifest, capabilities=frozenset({RunnerCapability.STATUS}))
    try:
        pin, title = _validated_source(transport, enable_pin=case != "github_capability_missing")
        try:
            select_runner(runner, _REQUIRED)
        except DomainError:
            raise _PreflightBlocked("runner_capability_missing") from None
    except _PreflightBlocked as error:
        if path.exists() or runner.snapshot():
            raise RuntimeError("Blocked fixture unexpectedly scheduled or launched a run") from None
        return {"state": "blocked", "reason_code": str(error), "attempts": 0, "accepted_launches": 0}

    result = _run_pilot_at(path, source_pin=pin, task_title=title, first_runner=runner)
    requests = [(request.method, request.url) for request in transport.requests]
    expected = [
        ("POST", _TOKEN_PATH), ("GET", _REPO_PATH), ("GET", f"{_REPO_PATH}/issues/{_ISSUE}"),
        ("GET", f"{_REPO_PATH}/git/ref/heads/{_BRANCH}"),
    ]
    if requests != expected:
        raise RuntimeError("Unexpected recorded request sequence")
    return {
        "state": "reconciled", "source_binding_verified": True, "recorded_reads": 3, "scm_writes": 0,
        "attempts": result["attempts"], "accepted_launches": result["accepted_launches"],
        "unique_deliveries": result["unique_deliveries"], "ambiguous_state": result["ambiguous_state"],
        "final_state": result["final_state"],
    }


_CASES = {
    "verified": None,
    "target_drift": "target_drift",
    "token_reference_mismatch": "token_reference_invalid",
    "token_reference_expired": "token_reference_invalid",
    "github_capability_missing": "github_capability_missing",
    "runner_capability_missing": "runner_capability_missing",
    "repository_drift": "repository_binding_drift",
    "task_scope_drift": "task_scope_mismatch",
}


def run_integrated_pilot() -> dict[str, object]:
    with TemporaryDirectory(prefix="mandor-recorded-source-") as directory:
        results = {
            case: _run_case(Path(directory) / f"{case}.sqlite", case)
            for case in _CASES
        }
    for case, expected in _CASES.items():
        report = results[case]
        if expected is None:
            valid = report["state"] == "reconciled" and report["accepted_launches"] == 1
        else:
            valid = report == {
                "state": "blocked", "reason_code": expected, "attempts": 0, "accepted_launches": 0,
            }
        if not valid:
            raise RuntimeError("Integrated fixture did not produce the expected result")
    return {
        "schema_version": 1, "evidence": "synthetic-only", "source": "recorded-github",
        "publish_authorized": False, "cases": results,
    }


def main() -> int:
    if sys.argv[1:]:
        print("This recorded fixture takes no arguments.", file=sys.stderr)
        return 2
    try:
        report = run_integrated_pilot()
    except Exception:  # noqa: BLE001 - never print fixture response details
        print(json.dumps({"evidence": "synthetic-only", "error": "recorded_pilot_failed"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
