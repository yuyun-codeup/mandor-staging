from __future__ import annotations

import json

import pytest

from mandor.project_access import (
    AccessDeniedError,
    DurableProjectAccessController,
    ProjectPolicy,
    QuotaExceededError,
    Role,
)


def test_durable_controller_persists_roles_quotas_and_audit(tmp_path):
    database = tmp_path / "access.sqlite"
    policy = ProjectPolicy(max_concurrency=1, max_artifact_bytes=10)
    with DurableProjectAccessController(database) as access:
        access.register_project("alpha", policy, owner_actor_id="owner")
        access.grant_role("alpha", "worker", Role.WORKER)
        assert access.authorize("alpha", actor_id="worker", action="run") is Role.WORKER
        assert access.reserve("alpha", "concurrency", actor_id="worker") == 0
        with pytest.raises(QuotaExceededError, match="quota_exceeded"):
            access.reserve("alpha", "concurrency", actor_id="worker")
        assert access.release("alpha", "concurrency") == 1

    with DurableProjectAccessController(database) as reopened:
        assert reopened.remaining("alpha", "concurrency") == 1
        assert reopened.authorize("alpha", actor_id="owner", action="manage_roles") is Role.PROJECT_ADMIN
        audit = reopened.audit("alpha")
        assert any(entry.reason_code == "quota_exceeded" and not entry.allowed for entry in audit)


def test_cross_project_and_unknown_actor_are_fail_closed(tmp_path):
    with DurableProjectAccessController(tmp_path / "access.sqlite") as access:
        access.register_project("alpha", owner_actor_id="a-owner")
        access.register_project("beta", owner_actor_id="b-owner")
        with pytest.raises(AccessDeniedError, match="cross_project_denied"):
            access.authorize(
                "alpha",
                actor_id="a-owner",
                action="read",
                target_project_id="beta",
            )
        with pytest.raises(AccessDeniedError, match="actor_not_member"):
            access.authorize("alpha", actor_id="b-owner", action="read")
        assert [entry.reason_code for entry in access.audit("alpha")] == [
            "cross_project_denied",
            "actor_not_member",
        ]


def test_project_scoped_keys_are_deterministic_and_separate():
    alpha = DurableProjectAccessController.scoped_storage_key("alpha", "sha256")
    beta = DurableProjectAccessController.scoped_storage_key("beta", "sha256")
    assert alpha == "alpha/sha256"
    assert beta != alpha
    assert DurableProjectAccessController.scoped_key_digest("alpha", "sha256") != (
        DurableProjectAccessController.scoped_key_digest("beta", "sha256")
    )
    with pytest.raises(ValueError):
        DurableProjectAccessController.scoped_storage_key("alpha", "../secret")


def test_project_snapshot_restore_does_not_touch_neighbor(tmp_path):
    source_db = tmp_path / "source.sqlite"
    target_db = tmp_path / "target.sqlite"
    with DurableProjectAccessController(source_db) as source:
        source.register_project("alpha", owner_actor_id="a-owner")
        source.grant_role("alpha", "worker", Role.WORKER)
        source.reserve("alpha", "queue_depth", 2, actor_id="worker", action="enqueue")
        snapshot = source.export_project("alpha")

    with DurableProjectAccessController(target_db) as target:
        target.register_project("neighbor", owner_actor_id="n-owner")
        target.restore_project(json.loads(json.dumps(snapshot)))
        assert target.remaining("alpha", "queue_depth") == 30
        assert target.authorize("neighbor", actor_id="n-owner", action="read") is Role.PROJECT_ADMIN
        with pytest.raises(AccessDeniedError, match="actor_not_member"):
            target.authorize("alpha", actor_id="n-owner", action="read")
        assert target.export_project("neighbor")["project_id"] == "neighbor"


def test_restore_rejects_scope_and_malformed_snapshot(tmp_path):
    with DurableProjectAccessController(tmp_path / "access.sqlite") as access:
        access.register_project("alpha", owner_actor_id="owner")
        snapshot = access.export_project("alpha")
        wrong = dict(snapshot)
        wrong["project_id"] = "beta"
        with pytest.raises(ValueError, match="scope mismatch"):
            access.restore_project(wrong)
        with pytest.raises(ValueError, match="unsupported"):
            access.restore_project({"schema_version": 9})
