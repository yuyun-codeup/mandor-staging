"""Failure-injection tests for the local/fake readiness evaluator."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mandor_lab.readiness import (
    ReadinessEvaluator,
    ReadinessInput,
    ReadinessReason,
    SecretReference,
)


def _evidence() -> ReadinessInput:
    return ReadinessInput(
        project_id="project-1",
        schema_version=2,
        expected_schema_version=2,
        integrity_ok=True,
        config_valid=True,
        required_capabilities=("runner.launch", "scm.read"),
        capabilities={"runner.launch": True, "scm.read": True},
        secret_refs=(SecretReference("secret://mandor/github", True),),
        queue_depth=1,
        queue_limit=10,
        outbox_age_seconds=2,
        outbox_age_limit_seconds=60,
        dead_letter_count=0,
        dead_letter_limit=0,
        recovery_count=0,
        recovery_limit=0,
        backup_valid=True,
        backup_age_seconds=30,
        backup_max_age_seconds=3600,
        audit_available=True,
        emergency_brake_active=False,
    )


def test_liveness_is_separate_and_readiness_passes_only_with_explicit_evidence() -> None:
    evaluator = ReadinessEvaluator()
    report = evaluator.evaluate(_evidence())
    assert report.ready is True
    assert report.failed_reasons == ()
    assert evaluator.liveness(process_alive=True).alive is True
    assert evaluator.liveness(process_alive=False).alive is False
    assert evaluator.liveness(process_alive=False).reason_code == "process_unhealthy"


def test_schema_integrity_and_config_fail_closed() -> None:
    evaluator = ReadinessEvaluator()
    cases = (
        (replace(_evidence(), schema_version=1), ReadinessReason.SCHEMA_VERSION_MISMATCH),
        (replace(_evidence(), integrity_ok=False), ReadinessReason.STORAGE_INTEGRITY_FAILED),
        (replace(_evidence(), config_valid=None), ReadinessReason.CONFIG_INVALID),
    )
    for evidence, reason in cases:
        report = evaluator.evaluate(evidence)
        assert report.ready is False
        assert reason in report.failed_reasons


def test_capabilities_and_secret_references_fail_closed() -> None:
    evaluator = ReadinessEvaluator()
    missing = replace(_evidence(), capabilities={"runner.launch": True})
    assert ReadinessReason.MISSING_CAPABILITY in evaluator.evaluate(missing).failed_reasons

    unhealthy = replace(
        _evidence(),
        capabilities={"runner.launch": True, "scm.read": False},
    )
    assert ReadinessReason.CAPABILITY_UNHEALTHY in evaluator.evaluate(unhealthy).failed_reasons

    unavailable_secret = replace(
        _evidence(),
        secret_refs=(SecretReference("secret://mandor/github", False),),
    )
    assert (
        ReadinessReason.SECRET_REFERENCE_UNAVAILABLE
        in evaluator.evaluate(unavailable_secret).failed_reasons
    )

    no_secret = replace(_evidence(), secret_refs=())
    assert ReadinessReason.MISSING_SECRET_REFERENCE in evaluator.evaluate(no_secret).failed_reasons


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("queue_depth", ReadinessReason.QUEUE_BACKLOG),
        ("outbox_age_seconds", ReadinessReason.OUTBOX_BACKLOG),
        ("dead_letter_count", ReadinessReason.DEAD_LETTER_BACKLOG),
        ("recovery_count", ReadinessReason.RECOVERY_BACKLOG),
    ],
)
def test_backlog_thresholds_fail_closed(field: str, reason: ReadinessReason) -> None:
    values = {
        "queue_depth": 11,
        "outbox_age_seconds": 61,
        "dead_letter_count": 1,
        "recovery_count": 1,
    }
    report = ReadinessEvaluator().evaluate(replace(_evidence(), **{field: values[field]}))
    assert report.ready is False
    assert reason in report.failed_reasons


def test_backup_audit_and_emergency_brake_checks() -> None:
    evaluator = ReadinessEvaluator()
    stale = replace(_evidence(), backup_age_seconds=3601)
    assert ReadinessReason.BACKUP_STALE in evaluator.evaluate(stale).failed_reasons

    unavailable = replace(_evidence(), backup_valid=None)
    assert ReadinessReason.BACKUP_UNAVAILABLE in evaluator.evaluate(unavailable).failed_reasons

    no_audit = replace(_evidence(), audit_available=False)
    assert ReadinessReason.AUDIT_UNAVAILABLE in evaluator.evaluate(no_audit).failed_reasons

    brake = replace(_evidence(), emergency_brake_active=True)
    assert ReadinessReason.EMERGENCY_BRAKE_ACTIVE in evaluator.evaluate(brake).failed_reasons


def test_project_scope_and_missing_metrics_are_safe_and_redacted() -> None:
    evaluator = ReadinessEvaluator()
    scoped = evaluator.evaluate(_evidence(), requested_project_id="project-other")
    assert ReadinessReason.PROJECT_SCOPE_MISMATCH in scoped.failed_reasons

    missing_metric = replace(_evidence(), emergency_brake_active=None)
    report = evaluator.evaluate(missing_metric)
    assert ReadinessReason.METRIC_UNAVAILABLE in report.failed_reasons

    safe = str(report.safe_dict())
    assert "secret://mandor/github" not in safe
    assert "publish_authorized" in safe
    assert report.safe_dict()["publish_authorized"] is False


def test_invalid_secret_reference_and_negative_metric_are_rejected() -> None:
    with pytest.raises(ValueError):
        SecretReference("raw secret value", True)
    with pytest.raises(ValueError):
        replace(_evidence(), queue_depth=-1)


def test_malformed_injected_evidence_is_rejected_before_evaluation() -> None:
    evidence = _evidence()
    with pytest.raises(TypeError):
        replace(evidence, capabilities={"runner.launch": "false", "scm.read": True})
    with pytest.raises(TypeError):
        replace(evidence, secret_refs=("secret://raw",))
    with pytest.raises(TypeError):
        SecretReference("secret://mandor/github", "true")
    with pytest.raises(TypeError):
        replace(evidence, integrity_ok="true")
    with pytest.raises(TypeError):
        replace(evidence, queue_depth=True)
    with pytest.raises(TypeError):
        replace(evidence, schema_version=True)
    with pytest.raises(ValueError):
        ReadinessEvaluator().evaluate(evidence, requested_project_id="project with spaces")
