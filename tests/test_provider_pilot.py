"""Fixture-only provider pilot and handoff contract tests."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from mandor import provider_pilot
from mandor.domain.errors import DomainError


def test_manifest_is_typed_bounded_and_always_hold() -> None:
    manifest = provider_pilot.PilotManifest.fixture()
    assert manifest.publish_authorized is False
    assert manifest.safe_dict()["human_gate"] == "HOLD"
    value = manifest.safe_dict()
    value.pop("publish_authorized")
    restored = provider_pilot.PilotManifest.from_mapping(value)
    assert restored == manifest


@pytest.mark.parametrize(
    "change",
    [
        {"authorization_scope": "token=raw-fixture"},
        {"human_gate": "approved"},
        {"unknown": "field"},
    ],
)
def test_manifest_rejects_raw_scope_gate_and_unknown_fields(change: dict[str, object]) -> None:
    value = provider_pilot.PilotManifest.fixture().safe_dict()
    value.pop("publish_authorized", None)
    value.update(change)
    with pytest.raises((DomainError, ValueError, TypeError)):
        provider_pilot.PilotManifest.from_mapping(value)


def test_manifest_rejects_raw_credential_shape() -> None:
    value = provider_pilot.PilotManifest.fixture().safe_dict()
    value.pop("publish_authorized", None)
    value["authorization_scope"] = "Bearer raw-fixture-token"
    with pytest.raises((DomainError, ValueError, TypeError)):
        provider_pilot.PilotManifest.from_mapping(value)


def test_pilot_report_contains_all_bounded_scenarios_and_external_hold() -> None:
    report = provider_pilot.run_pilot()
    assert report["evidence"] == "synthetic-only"
    assert report["external_effects"] is False
    assert report["release_decision"] == "HOLD"
    assert report["publish_authorized"] is False
    assert set(report["results"]) == {item.value for item in provider_pilot.PilotScenario}
    assert all(item["status"] == "passed" for item in report["results"].values())
    assert report["results"]["rate_limit"]["retry_after_seconds"] == 17
    assert report["results"]["unknown_reconcile"]["blind_retry"] is False
    assert report["results"]["target_drift"]["state"] == "blocked"


def test_pilot_report_never_contains_raw_secret_or_fixture_path() -> None:
    output = json.dumps(provider_pilot.run_pilot(), sort_keys=True)
    assert "raw-fixture-token" not in output
    assert "token=raw" not in output
    assert "mandor-provider-pilot-" not in output


def test_public_cli_runs_the_same_fixture_without_network() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "mandor", "provider-pilot"],
        text=True,
        capture_output=True,
        check=True,
    )
    assert not result.stderr
    report = json.loads(result.stdout)
    assert report["evidence"] == "synthetic-only"
    assert report["publish_authorized"] is False


def test_direct_module_rejects_arguments_without_echo() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "mandor.provider_pilot", "unexpected"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert "unexpected" not in result.stderr


def test_runner_and_provider_harness_can_be_constructed_with_fixture_manifest() -> None:
    harness = provider_pilot.FixtureProviderPilot(provider_pilot.PilotManifest.fixture())
    assert harness.run()["manifest"]["runner"] == "managed-fixture"
