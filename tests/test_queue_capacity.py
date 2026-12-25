from datetime import UTC, datetime

from mandor.queue_capacity import (
    CapacityReason,
    QueueCapacityLimits,
    QueueCapacityPolicy,
)
from mandor.storage.sqlite import SQLiteStore


def _project(store: SQLiteStore, project: str = "sample") -> None:
    store.create_project(project, "Fixture")


def test_atomic_admission_rejects_without_mutation(tmp_path):
    path = tmp_path / "capacity.sqlite"
    with SQLiteStore.open(path) as store:
        _project(store)
        policy = QueueCapacityPolicy(QueueCapacityLimits(max_depth=1, max_in_flight=1))
        accepted, value = policy.admit(
            store,
            "sample",
            lambda connection: connection.execute(
                """
                INSERT INTO jobs(job_id, project_id, kind, state, scheduled_at)
                VALUES ('job-1', 'sample', 'dispatch', 'pending', ?)
                """,
                (datetime.now(UTC).isoformat(),),
            ).rowcount,
        )
        assert accepted.admitted and value == 1
        rejected, value = policy.admit(
            store,
            "sample",
            lambda connection: connection.execute(
                """
                INSERT INTO jobs(job_id, project_id, kind, state, scheduled_at)
                VALUES ('job-2', 'sample', 'dispatch', 'pending', ?)
                """,
                (datetime.now(UTC).isoformat(),),
            ).rowcount,
        )
        assert not rejected.admitted
        assert rejected.reason is CapacityReason.QUEUE_CAPACITY_EXCEEDED
        assert value is None
        assert store._connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE project_id='sample'"
        ).fetchone()[0] == 1


def test_in_flight_rejection_and_project_isolation(tmp_path):
    path = tmp_path / "capacity-inflight.sqlite"
    with SQLiteStore.open(path) as store:
        for project in ("sample", "other"):
            _project(store, project)
        store.create_job("running", "sample", kind="dispatch")
        with store.transaction(immediate=True) as connection:
            connection.execute(
                "UPDATE jobs SET state='running', lease_id='lease-1' WHERE job_id='running'"
            )
        policy = QueueCapacityPolicy(QueueCapacityLimits(max_depth=4, max_in_flight=1))
        result, value = policy.admit(store, "sample", lambda connection: "not-called")
        assert not result.admitted
        assert result.reason is CapacityReason.QUEUE_IN_FLIGHT_EXCEEDED
        assert value is None
        other, value = policy.admit(store, "other", lambda connection: "other-accepted")
        assert other.admitted and value == "other-accepted"


def test_pure_evaluation_has_stable_reasons():
    policy = QueueCapacityPolicy(QueueCapacityLimits(max_depth=2, max_in_flight=2))
    assert (
        policy.evaluate("sample", queue_depth=2, in_flight=0).reason
        is CapacityReason.QUEUE_CAPACITY_EXCEEDED
    )
    assert (
        policy.evaluate("sample", queue_depth=0, in_flight=2).reason
        is CapacityReason.QUEUE_IN_FLIGHT_EXCEEDED
    )
