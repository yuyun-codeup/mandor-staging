import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from mandor_lab.application import ApplicationBoundary
from mandor_lab.observability import AuditLog
from mandor_lab.project_access import Role
from mandor_lab.project_quota import DurableProjectQuota
from mandor_lab.storage import sqlite as sqlite_store
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

_LIMITS = {
    "max_concurrency": 2, "max_artifact_bytes": 8, "max_retention_seconds": 30, "max_queue_depth": 4,
}


def _transport(store, project="alpha", actor="fixture-actor", role=Role.PROJECT_ADMIN):
    return LocalTransport(ApplicationBoundary(
        store=store, project_quota_view=DurableProjectQuota(store, project, actor, role)
    ))


def _invoke(transport, name, *, kind="command", **payload):
    return transport.handle({"kind": kind, "name": name, "payload": payload, "correlation_id": "fixture"})


def _configure(transport, project="alpha", key="policy-key-test", **limits):
    return _invoke(transport, "configure_project_quota", project_id=project, idempotency_key=key,
                   policy=_LIMITS | limits)


def _reserve(transport, project="alpha", key="request-key-test", quota="queue_depth", amount=1):
    return _invoke(transport, "reserve_project_quota", project_id=project, idempotency_key=key,
                   quota=quota, amount=amount)


def _remaining(db, project="alpha"):
    return _invoke(_transport(db, project, role=Role.AUDITOR), "project_quota_audit",
                   kind="query", project_id=project)["data"]["remaining"]


def test_owner_command_succeeds_and_outputs_only_synthetic_totals():
    result = subprocess.run(
        [sys.executable, "-m", "mandor_lab.quota_rehearsal"],
        text=True, capture_output=True, check=True,
    )
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "schema_version": 1, "evidence": "synthetic-only", "policy_and_usage_survived_reopen": True,
        "replayed": True, "over_limit_denied": True, "cross_project_denied": True,
        "remaining_concurrency": [0, 5],
    }


def test_upgrade_existing_fixture_preserves_data_and_durability(tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(sqlite_store, "MIGRATIONS", sqlite_store.MIGRATIONS[:2])
        with SQLiteStore.open(path) as old:
            old.create_project("alpha", "Existing fixture")
            old.create_task("task", "alpha", "Existing task")
    with SQLiteStore.open(path) as db:
        assert db.fetch_one("tasks", "task")["title"] == "Existing task"
        assert _configure(_transport(db), max_queue_depth=9)["ok"]
        worker = _transport(db, role=Role.WORKER)
        assert _reserve(worker, amount=3)["ok"]
    with SQLiteStore.open(path) as db:
        assert _remaining(db) == {"concurrency": 2, "artifact_bytes": 8, "retention_seconds": 30,
                                  "queue_depth": 6}
        assert _configure(_transport(db), max_queue_depth=9)["data"] == {
            "status": "configured", "replayed": True,
        }
        worker = _transport(db, role=Role.WORKER)
        assert _reserve(worker, amount=3)["data"] == {"status": "reserved", "replayed": True}
        assert _remaining(db)["queue_depth"] == 6


def test_role_scope_unbound_and_unconfigured_fail_closed():
    with SQLiteStore.open() as db:
        for project in ("alpha", "beta"):
            db.create_project(project, "Fixture")
        assert _configure(_transport(db))["ok"]
        assert _reserve(_transport(db, "beta"), "beta")["error"]["code"] == "forbidden"
        for wrong in (
            _transport(db, role=Role.REVIEWER),
            _transport(db, role=Role.AUDITOR),
            LocalTransport(ApplicationBoundary(store=db)),
        ):
            assert _reserve(wrong)["error"]["code"] == "forbidden"
        worker = _transport(db, role=Role.WORKER)
        assert _configure(worker)["error"]["code"] == "forbidden"
        assert _reserve(worker, "beta")["error"]["code"] == "forbidden"
        forged = _invoke(worker, "reserve_project_quota", project_id="alpha", quota="queue_depth",
                         amount=1, idempotency_key="fixture-forged", role="project_admin")
        assert forged["error"]["code"] == "invalid_request"
        assert _remaining(db)["queue_depth"] == 4
        assert _configure(_transport(db, "beta"), "beta")["ok"]
        assert _reserve(_transport(db, "beta"), "beta")["error"]["code"] == "forbidden"
        assert _remaining(db, "beta")["queue_depth"] == 4
        with db.transaction() as con:
            alpha = AuditLog().list_for_project(con, "alpha")
            beta = AuditLog().list_for_project(con, "beta")
        assert "cross_project_denied" in {entry.payload["reason_code"] for entry in alpha}
        assert "cross_project_denied" not in {entry.payload["reason_code"] for entry in beta}


def test_idempotent_limit_denial_replays_after_policy_change_and_conflict_is_audited():
    with SQLiteStore.open() as db:
        for project in ("alpha", "beta"):
            db.create_project(project, "Synthetic project")
            assert _configure(_transport(db, project), project)["ok"]
        alpha = _transport(db, actor="audit-hidden-actor", role=Role.WORKER)
        beta = _transport(db, "beta", role=Role.WORKER)
        assert _reserve(alpha, amount=4)["ok"]
        assert _reserve(beta, "beta", amount=2)["ok"]  # Same key, independent projects.
        denied = _reserve(alpha, key="fixture-limit")
        assert denied["error"]["details"]["reason_code"] == "quota_exceeded"
        smaller = _configure(_transport(db), key="lower-cap", max_queue_depth=3)
        assert smaller["error"]["details"]["reason_code"] == "policy_below_usage"
        assert _remaining(db)["queue_depth"] == 0
        assert _configure(_transport(db), key="higher-cap", max_queue_depth=5)["ok"]
        assert _reserve(alpha, key="fixture-limit") == denied
        for _ in range(2):
            conflict = _reserve(alpha, amount=1)
            assert conflict["error"]["details"]["reason_code"] == "idempotency_conflict"
        assert _reserve(alpha, key="fixture-new")["ok"]
        assert _remaining(db)["queue_depth"] == 0
        assert _remaining(db, "beta")["queue_depth"] == 2
        with db.transaction() as con:
            records = AuditLog().list_for_project(con, "alpha")
            dump = "\n".join(con.iterdump())
        reasons = [entry.payload["reason_code"] for entry in records]
        assert reasons.count("quota_exceeded") == reasons.count("idempotency_conflict") == 1
        assert "audit-hidden-actor" not in dump and "request-key-test" not in dump
        assert all("amount" not in entry.payload and "idempotency_key" not in entry.payload for entry in records)


def test_usage_and_receipt_roll_back_if_audit_fails(monkeypatch):
    with SQLiteStore.open() as db:
        db.create_project("alpha", "Synthetic project")
        admin = _transport(db)
        with monkeypatch.context() as patch:
            def fail(*args, **kwargs):
                raise sqlite3.OperationalError("synthetic disk failure")
            patch.setattr(AuditLog, "append", fail)
            error = _configure(admin)
            assert error["error"]["code"] == "storage_error"
        with db.transaction() as con:
            assert con.execute("SELECT count(*) FROM project_quota_policies").fetchone()[0] == 0
            assert con.execute("SELECT count(*) FROM project_quota_receipts").fetchone()[0] == 0
        assert _configure(admin)["data"]["replayed"] is False
        worker = _transport(db, role=Role.WORKER)
        with monkeypatch.context() as patch:
            patch.setattr(AuditLog, "append", fail)
            error = _reserve(worker, amount=3)
            assert error["error"]["code"] == "storage_error"
        assert _remaining(db)["queue_depth"] == 4
        assert _reserve(worker, amount=3)["data"]["replayed"] is False
        assert _remaining(db)["queue_depth"] == 1


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_connections_cannot_double_reserve(tmp_path, same_key):
    path = tmp_path / "fixture.sqlite"
    with SQLiteStore.open(path) as db:
        db.create_project("alpha", "Fixture")
        assert _configure(_transport(db), max_queue_depth=1)["ok"]
    barrier = Barrier(2)
    with SQLiteStore.open(path) as one, SQLiteStore.open(path) as two, ThreadPoolExecutor(2) as pool:
        def reserve(db, key):
            barrier.wait(timeout=3)
            return _reserve(_transport(db, role=Role.WORKER), key=key)

        first = pool.submit(reserve, one, "fixture-request")
        second = pool.submit(reserve, two, "fixture-request" if same_key else "fixture-other")
        results = [first.result(), second.result()]
        if same_key:
            assert sorted(result["data"]["replayed"] for result in results) == [False, True]
        else:
            assert sorted(result["ok"] for result in results) == [False, True]
            assert next(r for r in results if not r["ok"])["error"]["details"] == {
                "reason_code": "quota_exceeded",
            }
        assert _remaining(one)["queue_depth"] == 0


def test_bounds_are_exact_integers_and_no_sqlite_overflow():
    with SQLiteStore.open() as db:
        db.create_project("alpha", "Fixture")
        admin = _transport(db)
        for invalid in (True, -1, 2**63, "5", 2.0):
            assert _configure(admin, max_concurrency=invalid)["error"]["code"] == "invalid_request"
        assert _configure(admin, max_concurrency=2**63 - 1)["ok"]
        for invalid in (True, 0, 2**63, "1"):
            assert _reserve(admin, quota="concurrency", amount=invalid)["error"]["code"] == "invalid_request"
        assert _reserve(admin, quota="concurrency", amount=2**63 - 1)["ok"]
        over = _reserve(admin, key="overflow", quota="concurrency")
        assert over["error"]["details"] == {"reason_code": "quota_exceeded"}
        assert _remaining(db)["concurrency"] == 0


def test_same_key_under_different_principal_or_operation_never_replays_success():
    with SQLiteStore.open() as db:
        db.create_project("alpha", "Fixture")
        admin = _transport(db)
        assert _configure(admin, key="fixture-one-key")["ok"]
        conflict = _reserve(admin, key="fixture-one-key")
        assert conflict["error"]["details"] == {"reason_code": "idempotency_conflict"}
        first = _transport(db, actor="fixture-first", role=Role.WORKER)
        other = _transport(db, actor="fixture-second", role=Role.WORKER)
        assert _reserve(first)["ok"]
        conflict = _reserve(other)
        assert conflict["error"]["details"] == {"reason_code": "idempotency_conflict"}
        assert _remaining(db)["queue_depth"] == 3
