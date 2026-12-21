"""Regression for scope-safe disposable graph/accounting restore and persisted replay."""

import json
import sqlite3
import subprocess
import sys
from copy import deepcopy

import pytest

from mandor_lab.domain.errors import DomainError
from mandor_lab.observability import AuditLog
from mandor_lab.project_access import Role
from mandor_lab.project_quota import DurableProjectQuota
from mandor_lab.quota_rehearsal import _invoke, _transport
from mandor_lab.storage import project_quota_restore as restore
from mandor_lab.storage.project_restore import fixture_graph_source
from mandor_lab.storage.project_restore_plan import RestorePlanError

NEIGHBOR = "fixture-project-2"
CLI = [sys.executable, "-m", "mandor_lab.storage.project_quota_restore"]


@pytest.fixture
def snapshot():
    with fixture_graph_source() as (source, project):
        restore._configure(source, project)
        worker = _transport(source, project, Role.WORKER)
        request = {
            "project_id": project, "idempotency_key": "fixture-reserve",
            "quota": "concurrency", "amount": 2,
        }
        assert _invoke(worker, "reserve_project_quota", **request)["ok"]
        with source.transaction() as connection:
            bundle = restore._capture(connection, project, preflight=True)
            source_audit = AuditLog().list_for_project(connection, project)
        yield bundle, project, request, source_audit


def _target_state(destination, project):
    with destination.open() as store, store.transaction() as connection:
        exists = connection.execute(
            "SELECT 1 FROM projects WHERE project_id = ?", (project,),
        ).fetchone()
        return restore._scope_record(connection, NEIGHBOR), exists


def _seed(destination):
    with destination.open() as store:
        restore._seed_neighbor(store, NEIGHBOR, limit=9)


def test_cli_from_checkout_emits_deterministic_only_aggregates():
    first = subprocess.run(CLI, capture_output=True, check=False, timeout=12)
    second = subprocess.run(CLI, capture_output=True, check=False, timeout=12)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout and not first.stderr and not second.stderr
    result = json.loads(first.stdout)
    assert result == {
        "schema_version": 1, "evidence": "synthetic-only", "roundtrip_after_reopen": True,
        "graph": {"tasks": 1, "runs": 1, "steps": 1}, "quota_receipts": 2,
        "remaining_concurrency": 3, "reservation_replayed_without_new_usage": True,
        "source_unchanged": True, "neighbor_unchanged_and_access_denied": True,
        "new_provenance_events": 1, "historical_audit_and_authority_restored": False,
    }
    assert b"fixture-project" not in first.stdout
    assert b"fingerprint" not in first.stdout
    bad = subprocess.run([*CLI, "private-path"], capture_output=True, check=False, timeout=12)
    assert bad.returncode == 2 and not bad.stderr
    assert json.loads(bad.stdout) == {"evidence": "synthetic-only", "error": "invalid_arguments"}


def test_reopened_accounting_receipt_neither_authorizes_other_actor_nor_spends_twice(snapshot):
    bundle, project, request, source_audit = snapshot
    with restore._destination() as destination:
        _seed(destination)
        origin_neighbor, absent = _target_state(destination, project)
        assert absent is None
        digest = restore._digest(bundle)
        restore._apply(destination, bundle, project=project, expected_digest=digest)
        with destination.open() as store:
            with store.transaction() as connection:
                recovered, audit = restore._scope_record(connection, project)
                assert recovered == bundle
                assert len(audit) == 1
                assert audit[0].payload["snapshot_fingerprint"] == digest
                assert audit[0].action == "fixture.project_restore"
                assert audit[0].audit_id not in {a.audit_id for a in source_audit}

            worker = _transport(store, project, Role.WORKER)
            for _ in range(2):
                replay = _invoke(worker, "reserve_project_quota", **request)
                assert replay["data"] == {"status": "reserved", "replayed": True}
            stranger = DurableProjectQuota(store, project, "fixture-stranger", Role.WORKER)
            with pytest.raises(DomainError) as error:
                stranger.command("reserve_project_quota", request)
            assert error.value.details["reason_code"] == "idempotency_conflict"
            auditor = _transport(store, project, Role.AUDITOR)
            assert not _invoke(auditor, "reserve_project_quota", **request)["ok"]
            assert not _invoke(
                auditor, "project_quota_audit", kind="query", project_id=NEIGHBOR,
            )["ok"]
        with destination.open() as store, store.transaction() as connection:
            assert restore._capture(connection, project, preflight=False) == bundle
            assert restore._scope_record(connection, NEIGHBOR) == origin_neighbor
            assert sum(
                a.action == "fixture.project_restore"
                for a in AuditLog().list_for_project(connection, project)
            ) == 1


@pytest.mark.parametrize(
    "table,field,value,reason,reseal",
    [
        ("policy", "project_id", NEIGHBOR, "project_scope_denied", True),
        ("policy", "max_concurrency", True, "invalid_quota_policy", True),
        ("usage", "used", 6, "invalid_quota_usage", True),
        ("usage", "quota", "made_up", "invalid_quota_usage", True),
        ("receipts", "project_id", NEIGHBOR, "project_scope_denied", True),
        ("receipts", "request_fingerprint", "private-malformed",
         "invalid_receipt_fingerprint", True),
        ("receipts", "decision", "private-malformed", "invalid_quota_receipt", True),
        ("receipts", "key_fingerprint", "f" * 64,
         "accounting_snapshot_fingerprint_mismatch", False),
        ("receipts", "request_fingerprint", "f" * 64,
         "accounting_snapshot_fingerprint_mismatch", False),
    ],
)
def test_manifest_corruption_refuses_before_writes(snapshot, table, field, value, reason, reseal):
    bundle, project, *_ = snapshot
    corrupt = deepcopy(bundle)
    row = corrupt[table] if table == "policy" else corrupt[table][0]
    row[field] = value
    digest = restore._digest(corrupt if reseal else bundle)
    with restore._destination() as destination:
        _seed(destination)
        before = _target_state(destination, project)
        with pytest.raises(RestorePlanError, match=f"^{reason}$"):
            restore._apply(destination, corrupt, project=project, expected_digest=digest)
        assert _target_state(destination, project) == before


def test_wrong_bound_project_blocks_before_inserts(snapshot):
    bundle, project, *_ = snapshot
    with restore._destination() as destination:
        _seed(destination)
        before = _target_state(destination, project)
        with pytest.raises(RestorePlanError, match="project_scope_denied"):
            restore._apply(
                destination, bundle, project=NEIGHBOR, expected_digest=restore._digest(bundle),
            )
        assert _target_state(destination, project) == before


def test_insert_or_audit_failure_rolls_back_graph_quota_and_provenance(snapshot, monkeypatch):
    bundle, project, *_ = snapshot
    with restore._destination() as destination:
        _seed(destination)
        before = _target_state(destination, project)

        def refuse(*args, **kwargs):
            raise sqlite3.IntegrityError("private fixture rejection")

        with monkeypatch.context() as patch:
            patch.setattr(AuditLog, "append", refuse)
            with pytest.raises(RestorePlanError, match="^fixture_destination_conflict$"):
                restore._apply(destination, bundle, project=project,
                               expected_digest=restore._digest(bundle))
        assert _target_state(destination, project) == before
        with destination.open() as store, store.transaction() as connection:
            for table in ("tasks", "runs", "steps", "project_quota_receipts", "audit_records"):
                # Table names are fixed test constants, and the project ID is bound.
                assert not connection.execute(
                    f"SELECT 1 FROM {table} WHERE project_id = ?", (project,),
                ).fetchone()


def test_repeat_restore_does_not_replace_existing_destination(snapshot):
    bundle, project, _, _ = snapshot
    with restore._destination() as destination:
        _seed(destination)
        restore._apply(
            destination, bundle, project=project, expected_digest=restore._digest(bundle),
        )
        with pytest.raises(RestorePlanError, match="^fixture_destination_conflict$"):
            restore._apply(destination, bundle, project=project,
                           expected_digest=restore._digest(bundle))
        with destination.open() as store, store.transaction() as connection:
            restored, audit = restore._scope_record(connection, project)
            assert restored == bundle
            assert len(audit) == 1
