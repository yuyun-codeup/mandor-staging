from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.storage import SQLiteStore
from mandor_lab.storage.sqlite import MIGRATIONS


def test_migrations_are_repeatable_and_enable_sqlite_safety(tmp_path) -> None:
    path = tmp_path / "mandor.db"
    store = SQLiteStore.open(path)
    store.migrate()
    expected = [version for version, _ in MIGRATIONS]
    assert [row[0] for row in store._connection.execute(
        "SELECT version FROM schema_migrations ORDER BY version"
    )] == expected
    assert store._connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert store._connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    store.close()

    reopened = SQLiteStore.open(path)
    reopened.migrate()
    assert [row[0] for row in reopened._connection.execute(
        "SELECT version FROM schema_migrations ORDER BY version"
    )] == expected
    reopened.close()


def test_compare_and_set_rejects_stale_version(tmp_path) -> None:
    with SQLiteStore.open(tmp_path / "mandor.db") as store:
        store.create_project("project_1", "Example")
        store.create_task("task_1", "project_1", "Initial")
        assert store.compare_and_set(
            "tasks", "task_1", 1, {"state": "claimed"}, project_id="project_1"
        ) == 2

        with pytest.raises(DomainError) as error:
            store.compare_and_set(
                "tasks", "task_1", 1, {"state": "running"}, project_id="project_1"
            )

        assert error.value.code is ErrorCode.CONFLICT
        assert store.fetch_one("tasks", "task_1")["state"] == "claimed"


def test_idempotency_replays_result_and_rejects_payload_drift(tmp_path) -> None:
    with SQLiteStore.open(tmp_path / "mandor.db") as store:
        store.create_project("project_1", "Example")
        calls = 0

        def operation(connection):
            nonlocal calls
            calls += 1
            connection.execute(
                """
                INSERT INTO audit_records(
                    audit_id, project_id, action, actor_id, occurred_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("audit_1", "project_1", "command", "actor_1", "2026-01-01T00:00:00Z"),
            )
            return {"accepted": True, "sequence": 1}

        first = store.execute_idempotent(
            "project_1", "create_task", "request_1", {"title": "Example"}, operation
        )
        replay = store.execute_idempotent(
            "project_1", "create_task", "request_1", {"title": "Example"}, operation
        )
        assert first.result == replay.result == {"accepted": True, "sequence": 1}
        assert first.replayed is False
        assert replay.replayed is True
        assert calls == 1
        assert store._connection.execute(
            "SELECT COUNT(*) FROM audit_records"
        ).fetchone()[0] == 1

        with pytest.raises(DomainError) as error:
            store.execute_idempotent(
                "project_1", "create_task", "request_1", {"title": "Changed"}, operation
            )
        assert error.value.code is ErrorCode.CONFLICT


def test_transaction_rolls_back_partial_mutation(tmp_path) -> None:
    with SQLiteStore.open(tmp_path / "mandor.db") as store:
        with pytest.raises(RuntimeError), store.transaction(immediate=True) as connection:
            connection.execute(
                "INSERT INTO projects(project_id, name, created_at) VALUES (?, ?, ?)",
                ("project_1", "Transient", "2026-01-01T00:00:00Z"),
            )
            raise RuntimeError("abort")

        assert store.fetch_one("projects", "project_1") is None


def test_lease_takeover_increments_fencing_and_rejects_stale_writer(tmp_path) -> None:
    started = datetime(2026, 1, 1, tzinfo=UTC)
    with SQLiteStore.open(tmp_path / "mandor.db") as store:
        store.create_project("project_1", "Example")
        store.create_job("job_1", "project_1")
        first = store.acquire_lease(
            "project_1",
            "job",
            "job_1",
            "worker_a",
            ttl=timedelta(seconds=5),
            now=started,
        )
        with pytest.raises(DomainError) as error:
            store.acquire_lease(
                "project_1",
                "job",
                "job_1",
                "worker_b",
                ttl=timedelta(seconds=5),
                now=started + timedelta(seconds=1),
            )
        assert error.value.code is ErrorCode.CONFLICT

        second = store.acquire_lease(
            "project_1",
            "job",
            "job_1",
            "worker_b",
            ttl=timedelta(seconds=5),
            now=started + timedelta(seconds=6),
        )
        assert second.fencing_token == first.fencing_token + 1

        with pytest.raises(DomainError) as error:
            store.assert_lease(
                "project_1",
                "job",
                "job_1",
                first.lease_id,
                "worker_a",
                first.fencing_token,
                now=started + timedelta(seconds=6),
            )
        assert error.value.code is ErrorCode.LEASE_LOST

        assert store.compare_and_set(
            "jobs",
            "job_1",
            1,
            {"fencing_token": second.fencing_token},
            project_id="project_1",
        ) == 2

        with pytest.raises(DomainError) as error:
            store.fenced_compare_and_set(
                "jobs",
                "job_1",
                2,
                first.fencing_token,
                {"state": "running"},
                project_id="project_1",
            )
        assert error.value.code is ErrorCode.LEASE_LOST

        assert store.fenced_compare_and_set(
            "jobs",
            "job_1",
            2,
            second.fencing_token,
            {"state": "running"},
            project_id="project_1",
            now=started + timedelta(seconds=6),
        ) == 3


def test_composite_foreign_keys_reject_cross_project_relationships(tmp_path) -> None:
    with SQLiteStore.open(tmp_path / "mandor.db") as store:
        store.create_project("project_1", "First")
        store.create_project("project_2", "Second")
        store.create_task("task_1", "project_1", "First task")

        with pytest.raises(sqlite3.IntegrityError):
            store.create_run("run_1", "project_2", "task_1")

        store.create_run("run_1", "project_1", "task_1")
        store.create_step("step_1", "project_1", "run_1")

        with pytest.raises(sqlite3.IntegrityError):
            store.create_step("step_2", "project_2", "run_1")
        with pytest.raises(sqlite3.IntegrityError):
            store.create_attempt("attempt_1", "project_2", "run_1", "step_1")
