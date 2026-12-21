from __future__ import annotations

from collections.abc import Iterator

import pytest

from mandor_lab.application import ApplicationBoundary
from mandor_lab.project_access import (
    LocalProjectQuotaView,
    ProjectAccessController,
    ProjectPolicy,
    Role,
)
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport


@pytest.fixture
def store() -> Iterator[SQLiteStore]:
    database = SQLiteStore.open()
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def access() -> ProjectAccessController:
    controller = ProjectAccessController()
    controller.register_project("alpha", ProjectPolicy(2, 8, 60, 4))
    controller.register_project("beta", ProjectPolicy(5, 64, 180, 20))
    controller.reserve("alpha", "queue_depth", 2, actor_id="fixture-worker", role=Role.WORKER)
    return controller


def query(transport: LocalTransport, project_id: object) -> dict:
    return transport.handle({
        "kind": "query",
        "name": "project_quota_audit",
        "payload": {"project_id": project_id},
        "correlation_id": "quota-check",
    })


@pytest.mark.parametrize("role", [Role.AUDITOR, Role.PROJECT_ADMIN])
def test_project_quota_audit_reads_the_bound_project_only(store, access, role):
    view = LocalProjectQuotaView(access, "alpha", "fixture-user", role)
    transport = LocalTransport(ApplicationBoundary(store=store, project_quota_view=view))
    expected = {
        "correlation_id": "quota-check",
        "ok": True,
        "data": {
            "project_id": "alpha",
            "remaining": {
                "concurrency": 2,
                "artifact_bytes": 8,
                "retention_seconds": 60,
                "queue_depth": 2,
            },
        },
    }
    assert query(transport, "alpha") == expected
    assert query(transport, "alpha") == expected
    assert access.remaining("beta", "queue_depth") == 20


@pytest.mark.parametrize(
    ("role", "target", "audit_reason"),
    [
        (Role.WORKER, "alpha", "role_denied"),
        (Role.REVIEWER, "alpha", "role_denied"),
        (Role.AUDITOR, "beta", "cross_project_denied"),
        (Role.PROJECT_ADMIN, "beta", "cross_project_denied"),
    ],
)
def test_unauthorized_quota_audit_has_no_data(store, access, role, target, audit_reason):
    view = LocalProjectQuotaView(access, "alpha", "fixture-user", role)
    transport = LocalTransport(ApplicationBoundary(store=store, project_quota_view=view))
    response = query(transport, target)
    assert response == {
        "correlation_id": "quota-check",
        "ok": False,
        "error": {"code": "forbidden", "message": "Quota audit unavailable", "retryable": False},
    }
    assert access.audit()[-1].reason_code == audit_reason
    assert access.audit()[-1].allowed is False
    assert access.remaining("alpha", "queue_depth") == 2


def test_missing_binding_and_invalid_scope_do_not_return_quota(store, access):
    unbound = LocalTransport(ApplicationBoundary(store=store))
    result = query(unbound, "alpha")
    assert result["error"]["code"] == "forbidden"
    assert "data" not in result
    view = LocalProjectQuotaView(access, "alpha", "fixture-user", Role.AUDITOR)
    transport = LocalTransport(ApplicationBoundary(store=store, project_quota_view=view))
    before = access.audit()
    for project in (None, "  ", 1):
        result = query(transport, project)
        assert result["error"]["code"] == "invalid_request"
        assert "data" not in result
    assert access.audit() == before


def test_quota_audit_attributes_each_read_to_its_bound_principal(store, access):
    envelope = {
        "kind": "query",
        "name": "project_quota_audit",
        "correlation_id": "fixture-quota-panel",
        "payload": {
            "project_id": "alpha",
            "metadata": {"actor_id": "fixture-display", "role": "viewer", "panel": "quota"},
        },
    }
    start = len(access.audit())
    decisions = [
        ("fixture-auditor", Role.AUDITOR, True),
        ("fixture-worker", Role.WORKER, False),
    ]
    for actor, role, allowed in decisions:
        binding = LocalProjectQuotaView(access, "alpha", actor, role)
        transport = LocalTransport(ApplicationBoundary(store=store, project_quota_view=binding))
        response = transport.handle(envelope)
        assert response["correlation_id"] == envelope["correlation_id"]
        assert response["ok"] is allowed
        if allowed:
            assert response["data"]["remaining"]["queue_depth"] == 2
        else:
            assert response["error"]["code"] == "forbidden"
            assert "data" not in response

    assert [
        (record.actor_id, record.role, record.allowed, record.action, record.reason_code)
        for record in access.audit()[start:]
    ] == [
        ("fixture-auditor", "auditor", True, "audit", "authorized"),
        ("fixture-worker", "worker", False, "audit", "role_denied"),
    ]
