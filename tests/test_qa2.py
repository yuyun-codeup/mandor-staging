"""Tests for executable synthetic QA-2 rehearsal and evidence validation."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from mandor.qa2 import (
    EvidenceManifestValidator,
    QA2Error,
    RunnerConfig,
    SyntheticQA2Runner,
    scenario_registry,
    validate_manifest,
)


def test_registry_is_exactly_typed_and_complete() -> None:
    registry = scenario_registry()
    assert tuple(item.scenario_id for item in registry) == tuple(
        f"SR-{index:03d}" for index in range(1, 17)
    )
    assert all(item.evidence_class == "automated-local" for item in registry)
    assert all(item.precondition and item.fault_injection for item in registry)
    assert all(item.recovery_assertion and item.audit_requirement for item in registry)


def test_runner_executes_all_scenarios_deterministically() -> None:
    first = SyntheticQA2Runner().run()
    second = SyntheticQA2Runner().run()
    assert first.safe_dict() == second.safe_dict()
    assert len(first.scenarios) == 16
    assert all(item.status == "passed" for item in first.scenarios)
    assert all(item.recovery_verified and item.idempotent for item in first.scenarios)
    assert first.network_calls == first.provider_calls == first.credential_accesses == 0
    assert not first.publish_authorized
    assert not first.readiness_authorized
    assert not first.release_authorized


def test_every_scenario_has_unique_audit_and_safe_states() -> None:
    manifest = SyntheticQA2Runner().run()
    assert len(manifest.audit_ids) == len(set(manifest.audit_ids)) == 16
    assert {item.expected_state for item in manifest.scenarios} == {
        item.observed_state for item in manifest.scenarios
    }


def test_default_identity_is_hold_and_not_staging_evidence() -> None:
    manifest = SyntheticQA2Runner().run()
    result = validate_manifest(manifest)
    assert result.status == "HOLD"
    assert not result.valid
    assert "operator_missing" in result.reasons
    assert "reviewer_missing" in result.reasons
    assert manifest.safe_dict().get("operator") is None
    assert manifest.safe_dict().get("reviewer") is None


def test_supplied_identity_remains_hold_for_external_handoff() -> None:
    config = RunnerConfig(operator="operator-one", reviewer="reviewer-one")
    manifest = SyntheticQA2Runner(config).run()
    result = EvidenceManifestValidator().validate(manifest)
    assert result.valid
    assert result.status == "HOLD"
    assert "synthetic_only" in result.reasons
    assert manifest.safe_dict()["operator"] == "operator-one"


def test_duplicate_and_cross_project_evidence_is_rejected() -> None:
    manifest = SyntheticQA2Runner().run()
    duplicate = replace(manifest, scenarios=manifest.scenarios + (manifest.scenarios[0],))
    assert not validate_manifest(duplicate).valid
    changed = replace(manifest.scenarios[0], project_id="foreign-project")
    cross_project = replace(manifest, scenarios=(changed, *manifest.scenarios[1:]))
    assert "cross_project_evidence" in validate_manifest(cross_project).reasons


def test_secret_and_authorization_evidence_is_rejected() -> None:
    manifest = SyntheticQA2Runner().run()
    with pytest.raises(QA2Error, match="unsafe_residual_risk"):
        replace(manifest, residual_risk="token=supersecret")
    authorized = replace(manifest, publish_authorized=True)
    assert "authorization_flag_true" in validate_manifest(authorized).reasons


def test_report_is_bounded_and_contains_no_external_identifiers() -> None:
    manifest = SyntheticQA2Runner().run()
    raw = manifest.to_json(validate_manifest(manifest))
    assert len(raw.encode("utf-8")) <= 32_000
    assert "provider_id" not in raw
    assert "/home/" not in raw
    assert "-----BEGIN" not in raw
    assert all(f"SR-{index:03d}" in raw for index in range(1, 17))


def test_replay_is_idempotent_and_unknown_scenario_fails_closed() -> None:
    runner = SyntheticQA2Runner()
    assert runner.run_scenario("SR-008") == runner.run_scenario("SR-008")
    with pytest.raises(QA2Error, match="unknown_scenario"):
        runner.run_scenario("SR-999")


def test_cli_smoke_json_and_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    from mandor.qa2 import main

    assert main([]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["evidence_class"] == "automated-local"
    assert payload["not_staging_evidence"] is True
    assert payload["validation"]["status"] == "HOLD"
    assert len(payload["scenarios"]) == 16
    assert main([
        "--format",
        "markdown",
        "--operator",
        "operator-one",
        "--reviewer",
        "reviewer-one",
    ]) == 0
    markdown = capsys.readouterr().out
    assert "QA-2 synthetic rehearsal" in markdown
    assert "Validation: **HOLD**" in markdown


def test_invalid_input_is_safe_and_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    from mandor.qa2 import main

    assert main(["--commit-sha", "bad"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "HOLD"
    assert not payload["publish_authorized"]


def test_runner_config_rejects_unsafe_command() -> None:
    with pytest.raises(QA2Error, match="unsafe_command"):
        RunnerConfig(command="/tmp/unsafe-command")
