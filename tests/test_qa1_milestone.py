"""QA-1 regression evidence for the foundation vertical slice."""

from __future__ import annotations

import pytest

from mandor_lab.adapters import (
    FakeNotifier,
    FakePublisher,
    LocalScm,
    Notification,
    PublishRequest,
)
from mandor_lab.artifacts import LocalArtifactStore
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.observability import AuditLog, OutboxConsumer, OutboxEvent, TransactionalOutbox
from mandor_lab.scheduler import FakeDispatcher, LaunchStatus, Scheduler
from mandor_lab.storage import SQLiteStore


def test_qa1_empty_database_to_fake_publish_and_restart(tmp_path) -> None:
    database_path = tmp_path / "qa1.sqlite"
    artifact_root = tmp_path / "artifacts"

    with SQLiteStore.open(database_path) as database:
        database.create_project("project", "QA project")
        database.create_task("task", "project", "Foundation task")
        database.create_run("run", "project", "task", state="running")
        database.create_step("step", "project", "run", state="ready")

        assert database.compare_and_set(
            "tasks", "task", 1, {"state": "claimed"}, project_id="project"
        ) == 2
        assert database.compare_and_set(
            "tasks", "task", 2, {"state": "running"}, project_id="project"
        ) == 3

        scheduler = Scheduler(database, owner_id="worker-a")
        scheduled = scheduler.schedule_attempt(
            project_id="project",
            run_id="run",
            step_id="step",
            runner_id="fake",
            actor_id="worker-a",
            idempotency_key="qa1:attempt:1",
            attempt_id="attempt-1",
        )
        assert scheduled.state is AttemptState.PENDING

        dispatcher = FakeDispatcher()
        assert scheduler.dispatch_attempt("attempt-1", dispatcher) is AttemptState.DISPATCHED
        scheduler.apply_callback(
            "attempt-1",
            external_handle="fake:attempt-1",
            status=LaunchStatus.RUNNING,
        )
        scheduler.apply_callback(
            "attempt-1",
            external_handle="fake:attempt-1",
            status=LaunchStatus.SUCCEEDED,
        )

        artifact = LocalArtifactStore(artifact_root).put_bytes(
            b'{"result":"passed"}',
            media_type="application/json",
            classification="internal",
            producer_attempt_id="attempt-1",
        )
        with database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO artifacts(
                    artifact_id, project_id, digest, size_bytes, media_type,
                    backend, uri, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "artifact-1",
                    "project",
                    artifact.digest,
                    artifact.size_bytes,
                    artifact.media_type,
                    "local",
                    artifact.uri,
                    "2026-01-01T00:00:00Z",
                ),
            )
            connection.execute(
                """
                INSERT INTO gates(
                    gate_id, project_id, run_id, step_id, kind, required_role, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("gate-1", "project", "run", "step", "review", "reviewer", "waiting"),
            )
            connection.execute(
                """
                INSERT INTO publish_operations(
                    publish_operation_id, project_id, task_id, reviewed_head,
                    target_repository_role, target_ref, strategy, policy_revision, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "publish-1",
                    "project",
                    "task",
                    "reviewed-commit",
                    "primary",
                    "main",
                    "direct",
                    "policy-1",
                    "queued",
                ),
            )

        scm = LocalScm()
        scm.set_head("local", "main", "base-commit")
        publisher = FakePublisher(scm)
        with pytest.raises(DomainError) as denied:
            publisher.publish(
                PublishRequest(
                    "reviewed-commit",
                    "base-commit",
                    "local",
                    "main",
                    False,
                )
            )
        assert denied.value.code is ErrorCode.POLICY_FAILED

        database.compare_and_set(
            "gates",
            "gate-1",
            1,
            {"state": "approved", "reviewer_actor_id": "human-reviewer"},
            project_id="project",
        )
        with database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO reviews(
                    review_id, project_id, run_id, step_id, reviewer_actor_id,
                    decision, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "review-1",
                    "project",
                    "run",
                    "step",
                    "human-reviewer",
                    "approved",
                    "{}",
                    "2026-01-01T00:01:00Z",
                ),
            )

        published = publisher.publish(
            PublishRequest(
                "reviewed-commit",
                "base-commit",
                "local",
                "main",
                True,
                reviewer_actor_id="human-reviewer",
                approval_id="review-1",
            )
        )
        assert published.published_head == "reviewed-commit"
        database.compare_and_set(
            "publish_operations",
            "publish-1",
            1,
            {"state": "succeeded", "observed_target_head": "base-commit"},
            project_id="project",
        )
        assert database.compare_and_set(
            "tasks", "task", 3, {"state": "review"}, project_id="project"
        ) == 4
        assert database.compare_and_set(
            "tasks", "task", 4, {"state": "published"}, project_id="project"
        ) == 5

        audit = AuditLog()
        outbox = TransactionalOutbox()
        event = OutboxEvent(
            "publish-event-1",
            "project",
            "publish.succeeded",
            {"publish_operation_id": "publish-1", "artifact_digest": artifact.digest},
        )
        with database.transaction(immediate=True) as connection:
            audit.append(
                connection,
                audit_id="publish-audit-1",
                project_id="project",
                action="publish.succeeded",
                actor_id="human-reviewer",
                payload={"publish_operation_id": "publish-1"},
            )
            outbox.emit(connection, event)

        notifier = FakeNotifier()
        consumer = OutboxConsumer()
        first = consumer.consume(
            database._connection,
            event_id=event.event_id,
            consumer_id="qa-notifier",
            handler=lambda payload: notifier.send(Notification("publish", payload)),
        )
        replay = consumer.consume(
            database._connection,
            event_id=event.event_id,
            consumer_id="qa-notifier",
            handler=lambda payload: notifier.send(Notification("publish", payload)),
        )
        assert first.status == "delivered"
        assert replay.status == "replayed"
        assert len(notifier.messages) == 1

    with SQLiteStore.open(database_path) as reopened:
        assert reopened.fetch_one("tasks", "task")["state"] == "published"
        assert reopened.fetch_one("attempts", "attempt-1")["state"] == "succeeded"
        assert reopened.fetch_one("gates", "gate-1")["state"] == "approved"
        assert reopened.fetch_one("publish_operations", "publish-1")["state"] == "succeeded"
        assert reopened.fetch_one("outbox_events", "publish-event-1")["published_at"] is not None
        assert AuditLog().list_for_project(reopened._connection, "project")[0].action == (
            "attempt.scheduled"
        )
        assert LocalArtifactStore(artifact_root).get_bytes(artifact) == b'{"result":"passed"}'


def test_qa1_corrupt_or_missing_artifact_fails_closed(tmp_path) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts")
    artifact = store.put_bytes(b"trusted bytes")
    content_path = tmp_path / "artifacts" / artifact.digest[:2] / artifact.digest
    content_path.write_bytes(b"tampered bytes")

    with pytest.raises(DomainError) as corrupt:
        store.get_bytes(artifact)
    assert corrupt.value.code is ErrorCode.CONFLICT

    content_path.unlink()
    with pytest.raises(DomainError) as missing:
        store.get_bytes(artifact)
    assert missing.value.code is ErrorCode.ARTIFACT_MISSING


def test_qa1_scheduler_rejects_cross_project_dispatch_and_preserves_audit() -> None:
    with SQLiteStore.open() as database:
        database.create_project("project-a", "A")
        database.create_project("project-b", "B")
        database.create_task("task-a", "project-a", "A task")
        database.create_run("run-a", "project-a", "task-a", state="running")
        database.create_step("step-a", "project-a", "run-a", state="ready")
        scheduler = Scheduler(database, owner_id="worker-a")

        with pytest.raises(DomainError) as denied:
            scheduler.schedule_attempt(
                project_id="project-b",
                run_id="run-a",
                step_id="step-a",
                runner_id="fake",
                actor_id="worker-b",
                idempotency_key="qa1:cross-project",
                attempt_id="attempt-cross-project",
            )
        assert denied.value.code is ErrorCode.NOT_FOUND
        assert database._connection.execute(
            "SELECT COUNT(*) FROM attempts WHERE project_id = ?",
            ("project-b",),
        ).fetchone()[0] == 0
