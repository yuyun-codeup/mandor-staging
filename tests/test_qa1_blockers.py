"""QA-1 blocker evidence for scheduler exclusivity and lease expiry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.scheduler import Scheduler
from mandor_lab.storage import SQLiteStore


@pytest.mark.xfail(
    strict=True,
    reason="Known blocker: scheduler has no explicit step-scoped exclusivity policy",
)
def test_concurrent_attempts_for_one_step_are_rejected_or_policy_gated() -> None:
    with SQLiteStore.open() as database:
        database.create_project("project", "QA project")
        database.create_task("task", "project", "Task")
        database.create_run("run", "project", "task", state="running")
        database.create_step("step", "project", "run", state="ready")
        scheduler = Scheduler(database, owner_id="worker-a")

        scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="worker-a",
            idempotency_key="qa1:exclusive:1",
            attempt_id="attempt-1",
        )
        with pytest.raises(DomainError) as error:
            scheduler.schedule_attempt(
                project_id="project",
                run_id="run",
                step_id="step",
                runner_id="fake",
                actor_id="worker-b",
                idempotency_key="qa1:exclusive:2",
                attempt_id="attempt-2",
            )
        assert error.value.code is ErrorCode.CONFLICT


@pytest.mark.xfail(
    strict=True,
    reason="Known blocker: fenced_compare_and_set does not check lease expiry",
)
def test_expired_lease_cannot_mutate_a_fenced_row() -> None:
    with SQLiteStore.open() as database:
        database.create_project("project", "QA project")
        database.create_job("job", "project")
        expired_start = datetime.now(UTC) - timedelta(seconds=10)
        lease = database.acquire_lease(
            "project",
            "job",
            "job",
            "worker-a",
            ttl=timedelta(seconds=1),
            now=expired_start,
        )
        database.compare_and_set(
            "jobs",
            "job",
            1,
            {"fencing_token": lease.fencing_token},
            project_id="project",
        )

        with pytest.raises(DomainError) as error:
            database.fenced_compare_and_set(
                "jobs",
                "job",
                2,
                lease.fencing_token,
                {"state": "running"},
                project_id="project",
            )
        assert error.value.code is ErrorCode.LEASE_LOST
