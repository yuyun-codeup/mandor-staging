from __future__ import annotations

import pytest

from mandor_lab.project_access import (
    AccessDeniedError,
    ProjectAccessController,
    ProjectPolicy,
    QuotaExceededError,
    Role,
)


def test_role_matrix_allows_only_expected_project_actions() -> None:
    access = ProjectAccessController()
    access.register_project("project-a")

    access.authorize("project-a", actor_id="op", role=Role.OPERATOR, action="run")
    access.authorize("project-a", actor_id="review", role=Role.REVIEWER, action="review")
    access.authorize("project-a", actor_id="worker", role=Role.WORKER, action="report")
    access.authorize("project-a", actor_id="audit", role=Role.AUDITOR, action="audit")

    with pytest.raises(AccessDeniedError, match="role_denied"):
        access.authorize("project-a", actor_id="worker", role=Role.WORKER, action="review")

    assert access.audit()[-1].reason_code == "role_denied"
    assert access.audit()[-1].allowed is False


def test_cross_project_access_fails_closed_and_is_audited() -> None:
    access = ProjectAccessController()
    access.register_project("project-a")
    access.register_project("project-b")

    with pytest.raises(AccessDeniedError, match="cross_project_denied"):
        access.authorize(
            "project-a",
            actor_id="operator-a",
            role=Role.OPERATOR,
            action="read",
            target_project_id="project-b",
        )

    record = access.audit()[-1]
    assert record.safe_dict() == {
        "project_id": "project-a",
        "actor_id": "operator-a",
        "role": "operator",
        "action": "read",
        "allowed": False,
        "reason_code": "cross_project_denied",
    }


def test_unknown_project_and_invalid_role_do_not_leak_scope() -> None:
    access = ProjectAccessController()

    with pytest.raises(AccessDeniedError, match="unknown_project"):
        access.authorize("missing", actor_id="actor", role=Role.AUDITOR, action="read")

    with pytest.raises(ValueError, match="role is unknown"):
        access.authorize("missing", actor_id="actor", role="unknown", action="read")


def test_quotas_are_project_scoped_and_fail_closed() -> None:
    access = ProjectAccessController()
    access.register_project(
        "project-a",
        ProjectPolicy(max_concurrency=2, max_artifact_bytes=10, max_queue_depth=1),
    )
    access.register_project("project-b", ProjectPolicy(max_concurrency=1))

    access.reserve("project-a", "concurrency", 2, actor_id="worker-a", role=Role.WORKER)
    assert access.remaining("project-a", "concurrency") == 0
    with pytest.raises(QuotaExceededError, match="quota_exceeded"):
        access.reserve("project-a", "concurrency", actor_id="worker-a", role=Role.WORKER)

    access.reserve("project-b", "concurrency", actor_id="worker-b", role=Role.WORKER)
    assert access.remaining("project-b", "concurrency") == 0
    access.release("project-a", "concurrency", 1)
    assert access.remaining("project-a", "concurrency") == 1


def test_quota_validation_is_deterministic() -> None:
    access = ProjectAccessController()
    access.register_project("project-a", ProjectPolicy(max_queue_depth=1))

    with pytest.raises(ValueError, match="amount must be a positive integer"):
        access.reserve("project-a", "queue_depth", 0)

    with pytest.raises(ValueError, match="quota is unknown"):
        access.remaining("project-a", "not-a-quota")  # type: ignore[arg-type]
