"""Acceptance tests for the Phase 1 local vertical slice."""

from __future__ import annotations

import hashlib

import pytest

from mandor_lab.adapters import (
    FakeNotifier,
    FakePublisher,
    FakeRunner,
    FakeTracker,
    LocalScm,
    Notification,
    PublishRequest,
    RunnerRequest,
)
from mandor_lab.artifacts import LocalArtifactStore
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability import AuditLog, OutboxConsumer, OutboxEvent, TransactionalOutbox
from mandor_lab.storage import SQLiteStore


def test_empty_database_task_to_local_publish(tmp_path) -> None:
    with SQLiteStore.open() as database:
        database.create_project("project-1", "Demo")
        database.create_task("task-1", "project-1", "Build demo")
        tracker = FakeTracker()
        tracker.create_task("task-1", "Build demo")
        result = FakeRunner().run(RunnerRequest("attempt-1", ("echo", "ok")))
        assert result.status == "succeeded"

        scm = LocalScm()
        scm.set_head("local", "main", "base-commit")
        published = FakePublisher(scm).publish(
            PublishRequest(
                "reviewed-commit",
                "base-commit",
                "local",
                "main",
                True,
                reviewer_actor_id="human-1",
                approval_id="approval-1",
            )
        )
        assert published.published_head == "reviewed-commit"
        assert scm.current_head("local", "main") == "reviewed-commit"
        assert database.fetch_one("tasks", "task-1")["title"] == "Build demo"
        assert tmp_path.exists()


def test_artifact_store_hash_immutability_and_missing_content(tmp_path) -> None:
    store = LocalArtifactStore(tmp_path)
    content = b"immutable output"
    ref = store.put_bytes(
        content,
        media_type="text/plain",
        classification="internal",
        producer_attempt_id="attempt-1",
    )

    assert ref.digest == hashlib.sha256(content).hexdigest()
    assert ref.size_bytes == len(content)
    assert store.get_bytes(ref) == content
    assert store.get_metadata(ref).producer_attempt_id == "attempt-1"

    second = store.put_bytes(
        content,
        media_type="text/plain",
        classification="internal",
        producer_attempt_id="attempt-1",
    )
    assert second == ref

    with pytest.raises(DomainError) as missing:
        store.get_bytes("0" * 64)
    assert missing.value.code is ErrorCode.ARTIFACT_MISSING


def test_publish_requires_human_approval_and_rejects_target_drift() -> None:
    scm = LocalScm()
    scm.set_head("local", "main", "base-commit")
    publisher = FakePublisher(scm)

    with pytest.raises(DomainError) as unapproved:
        publisher.publish(
            PublishRequest(
                "reviewed-commit",
                "base-commit",
                "local",
                "main",
                False,
            )
        )
    assert unapproved.value.code is ErrorCode.POLICY_FAILED

    scm.set_head("local", "main", "drifted-commit")
    with pytest.raises(DomainError) as drifted:
        publisher.publish(
            PublishRequest(
                "reviewed-commit",
                "base-commit",
                "local",
                "main",
                True,
                reviewer_actor_id="human-1",
                approval_id="approval-1",
            )
        )
    assert drifted.value.code is ErrorCode.TARGET_DRIFT


def test_runner_rejects_publisher_credentials() -> None:
    request = RunnerRequest(
        "attempt-1",
        ("echo", "ok"),
        {"PUBLISHER_TOKEN": "do-not-pass-to-worker"},
    )
    with pytest.raises(DomainError) as forbidden:
        FakeRunner().run(request)
    assert forbidden.value.code is ErrorCode.FORBIDDEN


def test_audit_and_outbox_are_redacted_and_idempotent() -> None:
    with SQLiteStore.open() as database:
        database.create_project("project-1", "Demo")
        audit = AuditLog()
        outbox = TransactionalOutbox()
        event = OutboxEvent(
            "event-1",
            "project-1",
            "task.changed",
            {"task_id": "task-1", "api_token": "secret"},
        )
        with database.transaction(immediate=True) as connection:
            audit.append(
                connection,
                audit_id="audit-1",
                project_id="project-1",
                action="task.changed",
                actor_id="system",
                payload={"password": "secret", "task_id": "task-1"},
            )
            outbox.emit(connection, event)

        entries = audit.list_for_project(database._connection, "project-1")
        assert entries[0].payload["password"] == "***REDACTED***"

        notifier = FakeNotifier()
        consumer = OutboxConsumer()
        first = consumer.consume(
            database._connection,
            event_id="event-1",
            consumer_id="notifier",
            handler=lambda payload: notifier.send(Notification("task", payload)),
        )
        replay = consumer.consume(
            database._connection,
            event_id="event-1",
            consumer_id="notifier",
            handler=lambda payload: notifier.send(Notification("task", payload)),
        )
        assert first.status == "delivered"
        assert replay.status == "replayed"
        assert len(notifier.messages) == 1
        assert notifier.messages[0].payload["api_token"] == "***REDACTED***"


def test_notification_failure_does_not_rollback_domain_mutation_or_outbox() -> None:
    with SQLiteStore.open() as database:
        database.create_project("project-1", "Demo")
        outbox = TransactionalOutbox()
        event = OutboxEvent("event-2", "project-1", "task.changed", {"task_id": "task-2"})
        with database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO tasks(task_id, project_id, title, state, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("task-2", "project-1", "Committed task", "ready", "2026-01-01T00:00:00Z"),
            )
            outbox.emit(connection, event)

        notifier = FakeNotifier()
        notifier.fail_next()
        first = OutboxConsumer().consume(
            database._connection,
            event_id="event-2",
            consumer_id="notifier",
            handler=lambda payload: notifier.send(Notification("task", payload)),
        )
        assert first.status == "retry_scheduled"
        assert database.fetch_one("tasks", "task-2")["title"] == "Committed task"

        second = OutboxConsumer().consume(
            database._connection,
            event_id="event-2",
            consumer_id="notifier",
            handler=lambda payload: notifier.send(Notification("task", payload)),
        )
        assert second.status == "delivered"
        assert database.fetch_one("outbox_events", "event-2")["published_at"] is not None


def test_repeated_consumer_failure_is_dead_lettered() -> None:
    with SQLiteStore.open() as database:
        database.create_project("project-1", "Demo")
        event = OutboxEvent("event-3", "project-1", "task.changed", {"task_id": "task-3"})
        with database.transaction(immediate=True) as connection:
            TransactionalOutbox().emit(connection, event)

        consumer = OutboxConsumer(max_attempts=2)
        handler = lambda _payload: (_ for _ in ()).throw(RuntimeError("unavailable"))
        first = consumer.consume(
            database._connection,
            event_id="event-3",
            consumer_id="notifier",
            handler=handler,
        )
        second = consumer.consume(
            database._connection,
            event_id="event-3",
            consumer_id="notifier",
            handler=handler,
        )
        assert first.status == "retry_scheduled"
        assert second.status == "dead_lettered"
        assert database._connection.execute(
            "SELECT COUNT(*) FROM dead_letters WHERE dead_letter_id = ?",
            ("dead-event-3-notifier",),
        ).fetchone()[0] == 1
