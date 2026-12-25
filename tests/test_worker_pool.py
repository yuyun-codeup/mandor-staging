"""Tests for the durable worker-pool watch fixture."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from mandor.worker_pool import (
    PoolErrorCode,
    TaskOutcome,
    TaskStatus,
    WorkerPool,
    WorkerPoolError,
    WorkerStatus,
)


def stamp() -> datetime:
    return datetime(2026, 12, 25, 0, 0, tzinfo=UTC)


def register(pool: WorkerPool, project: str, worker: str, capabilities: tuple[str, ...]):
    return pool.register_worker(
        project,
        worker,
        capabilities,
        worker_id=worker,
        lease_ttl=timedelta(seconds=10),
        now=stamp(),
    )


def test_worker_registry_is_durable_and_stale_heartbeat_fails(tmp_path):
    database = tmp_path / "workers.sqlite"
    with WorkerPool.open(str(database)) as pool:
        lease = register(pool, "project-a", "worker-a", ("python",))
        assert lease.status is WorkerStatus.IDLE
        assert pool.heartbeat("worker-a", lease.lease_id, now=stamp() + timedelta(seconds=2)).status is (
            WorkerStatus.IDLE
        )
        with pytest.raises(WorkerPoolError) as stale:
            pool.heartbeat(
                "worker-a",
                lease.lease_id,
                now=stamp() + timedelta(seconds=13),
            )
        assert stale.value.code is PoolErrorCode.LEASE_LOST
        assert pool.expire_leases(now=stamp() + timedelta(seconds=13)) == 1

    with WorkerPool.open(str(database)) as restarted:
        resumed = restarted.resume_worker("worker-a", now=stamp() + timedelta(seconds=14))
        assert resumed.lease_epoch == 2
        assert resumed.status is WorkerStatus.IDLE
        report = restarted.report("project-a", now=stamp() + timedelta(seconds=14))
        assert report["workers"][0]["worker_id"] == "worker-a"
        assert report["not_staging_evidence"] is True


def test_two_workers_cannot_claim_one_task(tmp_path):
    database = tmp_path / "claims.sqlite"
    with WorkerPool.open(str(database)) as pool:
        register(pool, "project-a", "worker-a", ("python",))
        register(pool, "project-a", "worker-b", ("python",))
        pool.create_task("project-a", "issue-one", "Complete issue one", required_capabilities=("python",), now=stamp())
    barrier = threading.Barrier(2)

    def claim(worker: str):
        with WorkerPool.open(str(database)) as pool:
            lease = pool.report("project-a", now=stamp())["workers"]
            next(item for item in lease if item["worker_id"] == worker)
            connection = pool._connection
            worker_row = connection.execute(
                "SELECT lease_id FROM worker_pool_workers WHERE worker_id = ?",
                (worker,),
            ).fetchone()
            assert worker_row is not None
            barrier.wait(timeout=10)
            return pool.claim_next(worker, worker_row["lease_id"], now=stamp())

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(claim, ("worker-a", "worker-b"))
    assignments = [item for item in (first, second) if item is not None]
    assert len(assignments) == 1
    assert assignments[0].task_id == "issue-one"
    assert assignments[0].attempt == 1


def test_dependency_ready_completion_claims_next_whole_issue_atomically():
    with WorkerPool.open() as pool:
        lease = register(pool, "project-a", "worker-a", ("all",))
        pool.create_task("project-a", "foundation", "Foundation", required_capabilities=("all",), now=stamp())
        pool.create_task(
            "project-a",
            "dependent",
            "Dependent feature",
            dependencies=("foundation",),
            required_capabilities=("all",),
            now=stamp(),
        )
        first = pool.claim_next("worker-a", lease.lease_id, now=stamp())
        assert first is not None and first.task_id == "foundation"
        completion = pool.complete(
            "worker-a",
            lease.lease_id,
            "foundation",
            TaskOutcome.SUCCEEDED,
            now=stamp(),
        )
        assert completion.status is TaskStatus.SUCCEEDED
        assert completion.next_assignment is not None
        assert completion.next_assignment.task_id == "dependent"
        assert completion.next_assignment.attempt == 1


def test_capability_and_project_mismatch_fail_closed_with_audit():
    with WorkerPool.open() as pool:
        lease = register(pool, "project-a", "worker-a", ("python",))
        other = register(pool, "project-b", "worker-b", ("python",))
        pool.create_task(
            "project-a",
            "secure-issue",
            "secret token should not be reported",
            required_capabilities=("security",),
            now=stamp(),
        )
        with pytest.raises(WorkerPoolError) as capability:
            pool.claim_task("worker-a", lease.lease_id, "secure-issue", now=stamp())
        assert capability.value.code is PoolErrorCode.CAPABILITY_MISMATCH
        pool.create_task("project-b", "other-issue", "Other project", now=stamp())
        with pytest.raises(WorkerPoolError) as scope:
            pool.claim_task("worker-a", lease.lease_id, "other-issue", now=stamp())
        assert scope.value.code is PoolErrorCode.PROJECT_SCOPE_MISMATCH
        report = pool.report("project-a", now=stamp())
        reasons = {item["reason"] for item in report["audit"]}
        assert "capability_mismatch" in reasons
        assert other.project_id == "project-b"


def test_expired_lease_requeues_once_and_resume_can_claim_again():
    with WorkerPool.open() as pool:
        lease = register(pool, "project-a", "worker-a", ("python",))
        pool.create_task("project-a", "issue-one", "Retryable issue", required_capabilities=("python",), now=stamp())
        assignment = pool.claim_next("worker-a", lease.lease_id, now=stamp())
        assert assignment is not None
        assert pool.expire_leases(now=stamp() + timedelta(seconds=11)) == 2
        assert pool.expire_leases(now=stamp() + timedelta(seconds=12)) == 0
        resumed = pool.resume_worker("worker-a", now=stamp() + timedelta(seconds=12))
        second = pool.claim_next("worker-a", resumed.lease_id, now=stamp() + timedelta(seconds=12))
        assert second is not None
        assert second.task_id == assignment.task_id
        assert second.attempt == 2


def test_unknown_requires_reconciliation_and_never_auto_requeues():
    with WorkerPool.open() as pool:
        lease = register(pool, "project-a", "worker-a", ("python",))
        pool.create_task("project-a", "issue-one", "Ambiguous issue", now=stamp())
        assignment = pool.claim_next("worker-a", lease.lease_id, now=stamp())
        assert assignment is not None
        unknown = pool.complete(
            "worker-a",
            lease.lease_id,
            "issue-one",
            TaskOutcome.UNKNOWN,
            now=stamp(),
        )
        assert unknown.status is TaskStatus.UNKNOWN
        assert pool.watch("project-a", now=stamp())["task_counts"]["unknown"] == 1
        with pytest.raises(WorkerPoolError) as duplicate:
            pool.reconcile_unknown("issue-one", TaskOutcome.UNKNOWN, now=stamp())
        assert duplicate.value.code is PoolErrorCode.UNKNOWN_REQUIRES_RECONCILIATION
        reconciled = pool.reconcile_unknown("issue-one", TaskOutcome.SUCCEEDED, now=stamp())
        assert reconciled.status is TaskStatus.SUCCEEDED


def test_watch_assigns_dependency_ready_tasks_to_synthetic_five_workers_plus_qa():
    with WorkerPool.open() as pool:
        workers = WorkerPool.seed_synthetic(pool, now=stamp())
        assert len(workers) == 6
        assert {worker.role for worker in workers} == {
            "foundation",
            "scheduler",
            "adapter",
            "security",
            "documentation",
            "qa-sentinel",
        }
        report = pool.watch("fixture-project", now=stamp(), max_assignments=6)
        assigned = [
            worker["assigned"]["task_id"]
            for worker in report["workers"]
            if worker["assigned"] is not None
        ]
        assert set(assigned) == {
            "issue-foundation",
            "issue-adapter",
            "issue-security",
            "issue-docs",
        }
        assert "issue-scheduler" not in assigned
        assert report["evidence_class"] == "automated-local"
        assert report["provider_authorized"] is False
        assert report["release_authorized"] is False


def test_report_is_bounded_redacted_and_does_not_claim_staging():
    with WorkerPool.open() as pool:
        lease = register(pool, "project-a", "worker-a", ("python",))
        pool.create_task(
            "project-a",
            "issue-secret",
            "credential token /home/agent/private",
            required_capabilities=("python",),
            now=stamp(),
        )
        assignment = pool.claim_next("worker-a", lease.lease_id, now=stamp())
        assert assignment is not None
        report = pool.report("project-a", now=stamp(), max_workers=1, max_candidates=1, max_audit=2)
        assigned = report["workers"][0]["assigned"]
        assert assigned["title"] == "[redacted]"
        assert len(report["workers"]) == 1
        assert len(report["audit"]) <= 2
        serialized = json.dumps(report, sort_keys=True)
        assert "credential token" not in serialized
        assert report["not_staging_evidence"] is True


def test_finished_worker_cannot_claim_new_work():
    with WorkerPool.open() as pool:
        lease = register(pool, "project-a", "worker-a", ("python",))
        pool.finish_worker("worker-a", lease.lease_id, now=stamp())
        pool.create_task("project-a", "issue-one", "Issue one", now=stamp())
        with pytest.raises(WorkerPoolError) as error:
            pool.claim_next("worker-a", lease.lease_id, now=stamp())
        assert error.value.code is PoolErrorCode.CONFLICT


def test_cli_demo_emits_safe_local_report(capsys):
    from mandor.worker_pool import main

    assert main(["--seed-five-workers"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["evidence_class"] == "automated-local"
    assert output["not_staging_evidence"] is True
    assert len(output["workers"]) == 6
