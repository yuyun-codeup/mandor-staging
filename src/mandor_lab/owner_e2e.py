"""Owner-invoked rehearsal of the existing Mandor fake boundaries.

This is a test harness, not an application orchestrator, provider driver, or
release check. It only uses bundled synthetic inputs and disposable storage.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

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
from mandor_lab.domain.states import AttemptState
from mandor_lab.observability import AuditLog, OutboxConsumer, OutboxEvent, TransactionalOutbox
from mandor_lab.scheduler import FakeDispatcher, LaunchStatus, Scheduler
from mandor_lab.storage import SQLiteStore

_PROJECT = "fixture-project"
_TASK = "fixture-task"
_RUN = "fixture-run"
_STEP = "fixture-step"
_ATTEMPT = "fixture-attempt"
_REVIEWER = "fixture-reviewer"
_KEY = "fixture-dispatch"
_EVENT = "fixture-publish"
_BASE = "fixture-base"
_REVIEWED = "fixture-reviewed"
_STAMP = "2000-01-01T00:00:00Z"


class _FixtureFailure(Exception):
    """A fixed-name invariant did not hold."""


def _check(condition: bool, name: str) -> None:
    if not condition:
        raise _FixtureFailure(name)


def _must_deny(code, action) -> None:
    try:
        action()
    except DomainError as error:
        _check(error.code is code, "unexpected_error_code")
    else:
        raise _FixtureFailure("unexpected_acceptance")


def _schedule(database):
    tracker = FakeTracker()
    task = tracker.create_task(_TASK, "Synthetic owner task")
    database.create_project(_PROJECT, "Synthetic project")
    database.create_task(task.task_id, _PROJECT, task.title, state=task.state)
    database.compare_and_set("tasks", _TASK, 1, {"state": "claimed"}, project_id=_PROJECT)
    database.compare_and_set("tasks", _TASK, 2, {"state": "running"}, project_id=_PROJECT)
    database.create_run(_RUN, _PROJECT, _TASK, state="running")
    database.create_step(_STEP, _PROJECT, _RUN, state="ready")
    scheduler = Scheduler(database, owner_id="fixture-worker")
    args = {
        "project_id": _PROJECT,
        "run_id": _RUN,
        "step_id": _STEP,
        "runner_id": "fake",
        "actor_id": "fixture-worker",
        "idempotency_key": _KEY,
        "attempt_id": _ATTEMPT,
    }
    first = scheduler.schedule_attempt(**args)
    replay = scheduler.schedule_attempt(**args)
    job = database.fetch_one("jobs", first.job_id)
    _check(
        first == replay and job is not None and job["state"] == "pending",
        "durable_schedule_or_replay",
    )
    return scheduler, first.job_id


def _finish_attempt(scheduler, dispatcher) -> bytes:
    # FakeRunner records a result; it does not spawn a command.
    result = FakeRunner().run(RunnerRequest(_ATTEMPT, ("synthetic-operation",)))
    _check(result.exit_code == 0 and result.status == "succeeded", "fake_runner_result")
    observation = dispatcher.observe(idempotency_key=_KEY)
    _check(observation is not None, "accepted_handle")
    current = scheduler.apply_callback(
        _ATTEMPT, external_handle=observation.external_handle, status=LaunchStatus.RUNNING
    )
    _check(current is AttemptState.RUNNING, "running_callback")
    finished = scheduler.apply_callback(
        _ATTEMPT, external_handle=observation.external_handle, status=LaunchStatus(result.status)
    )
    _check(finished is AttemptState.SUCCEEDED, "terminal_callback")
    return result.output.encode()


def _review(database, artifact):
    with database.transaction() as con:
        con.execute(
            "INSERT INTO artifacts(artifact_id, project_id, digest, size_bytes, media_type,"
            " backend, uri, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_EVENT, _PROJECT, artifact.digest, artifact.size_bytes, artifact.media_type,
             "local", artifact.uri, _STAMP),
        )
        con.execute(
            """
            INSERT INTO gates (gate_id, project_id, run_id, step_id, kind, required_role, state)
            VALUES (?, ?, ?, ?, 'review', 'reviewer', 'waiting')
            """,
            ("fixture-gate", _PROJECT, _RUN, _STEP),
        )
        con.execute(
            """
            INSERT INTO publish_operations (publish_operation_id, project_id, task_id,
                reviewed_head, target_repository_role, target_ref, strategy, policy_revision, state)
            VALUES (?, ?, ?, ?, 'primary', 'fixture-ref', 'direct', 'fixture-policy', 'queued')
            """,
            (_EVENT, _PROJECT, _TASK, _REVIEWED),
        )
    database.compare_and_set("tasks", _TASK, 3, {"state": "review"}, project_id=_PROJECT)
    database.compare_and_set(
        "gates", "fixture-gate", 1, {"state": "approved", "reviewer_actor_id": _REVIEWER},
        project_id=_PROJECT,
    )
    # The owner/reviewer is a fixed fixture, never an identity from a live service.
    with database.transaction() as con:
        con.execute(
            """
            INSERT INTO reviews (review_id, project_id, run_id, step_id, reviewer_actor_id,
                                 decision, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, 'approved', '{}', ?)
            """,
            ("fixture-approval", _PROJECT, _RUN, _STEP, _REVIEWER, _STAMP),
        )
        review = con.execute(
            """
            SELECT r.review_id, g.reviewer_actor_id
            FROM reviews AS r JOIN gates AS g USING (project_id, run_id, step_id)
            WHERE r.project_id = ? AND r.run_id = ? AND r.step_id = ?
              AND r.decision = 'approved' AND g.state = 'approved'
              AND g.reviewer_actor_id = r.reviewer_actor_id
            """,
            (_PROJECT, _RUN, _STEP),
        ).fetchone()
        _check(review is not None, "explicit_fixture_review")
        return review


def _record_outcome(database, reviewer, artifact):
    database.compare_and_set(
        "publish_operations", _EVENT, 1, {"state": "succeeded", "observed_target_head": _BASE},
        project_id=_PROJECT,
    )
    database.compare_and_set("tasks", _TASK, 4, {"state": "published"}, project_id=_PROJECT)
    with database.transaction() as con:
        AuditLog().append(
            con, audit_id="fixture-audit", project_id=_PROJECT, action="publish.succeeded",
            actor_id=reviewer, payload={"publish_operation_id": _EVENT},
        )
        TransactionalOutbox().emit(
            con, OutboxEvent(_EVENT, _PROJECT, "publish.succeeded", {"artifact_digest": artifact.digest})
        )


def _deliver_after_restart(path):
    notifier = FakeNotifier()
    notifier.fail_next()
    consumer = OutboxConsumer(max_attempts=2)
    with closing(sqlite3.connect(path, isolation_level=None)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        statuses = [
            consumer.consume(
                con, event_id=_EVENT, consumer_id="fixture-notifier",
                handler=lambda payload: notifier.send(Notification("fixture-topic", payload)),
            ).status
            for _ in range(3)
        ]
        _check(
            statuses == ["retry_scheduled", "delivered", "replayed"] and len(notifier.messages) == 1,
            "outbox_retry_and_dedup",
        )
        actions = {entry.action for entry in AuditLog().list_for_project(con, _PROJECT)}
        _check({"attempt.scheduled", "publish.succeeded"} <= actions, "persisted_audit")


def _happy_path(directory):
    path = directory / "fixture.sqlite"
    artifact_store = LocalArtifactStore(directory / "artifacts")
    with SQLiteStore.open(path) as database:
        scheduler, _ = _schedule(database)
        dispatcher = FakeDispatcher()
        _check(
            scheduler.dispatch_attempt(_ATTEMPT, dispatcher) is AttemptState.DISPATCHED,
            "dispatch",
        )
        database.compare_and_set("steps", _STEP, 1, {"state": "running"}, project_id=_PROJECT)
        output = _finish_attempt(scheduler, dispatcher)
        artifact = artifact_store.put_bytes(output, producer_attempt_id=_ATTEMPT)
        _check(artifact_store.get_bytes(artifact) == output, "artifact_roundtrip")
        database.compare_and_set("steps", _STEP, 2, {"state": "succeeded"}, project_id=_PROJECT)
        database.compare_and_set("runs", _RUN, 1, {"state": "succeeded"}, project_id=_PROJECT)
        review = _review(database, artifact)
        scm = LocalScm()
        scm.set_head("fixture", "fixture-ref", _BASE)
        publisher = FakePublisher(scm)
        published = publisher.publish(
            PublishRequest(_REVIEWED, _BASE, "fixture", "fixture-ref", True,
                           reviewer_actor_id=review["reviewer_actor_id"],
                           approval_id=review["review_id"])
        )
        _check(
            published.published_head == scm.current_head("fixture", "fixture-ref") == _REVIEWED,
            "reviewed_head",
        )
        _record_outcome(database, review["reviewer_actor_id"], artifact)
    with SQLiteStore.open(path) as reopened:
        for table, row_id, state in (
            ("attempts", _ATTEMPT, "succeeded"), ("steps", _STEP, "succeeded"),
            ("runs", _RUN, "succeeded"), ("gates", "fixture-gate", "approved"),
            ("publish_operations", _EVENT, "succeeded"), ("tasks", _TASK, "published"),
        ):
            row = reopened.fetch_one(table, row_id)
            _check(row is not None and row["state"] == state, "persisted_lifecycle")
        ref = reopened.fetch_one("artifacts", _EVENT)
        _check(
            ref is not None and ref["digest"] == artifact.digest
            and artifact_store.get_bytes(artifact) == output,
            "persisted_artifact_binding",
        )
    _deliver_after_restart(path)


class _CountingDispatcher(FakeDispatcher):
    """Count launch calls, not merely distinct idempotency keys."""

    calls = 0

    def launch(self, *, idempotency_key, attempt_id, runner_id):
        self.calls += 1
        return super().launch(
            idempotency_key=idempotency_key, attempt_id=attempt_id, runner_id=runner_id
        )


def _recovery(_directory):
    with SQLiteStore.open() as database:
        scheduler, job_id = _schedule(database)
        dispatcher = _CountingDispatcher()
        dispatcher.fail_before_accept = True
        _check(
            scheduler.dispatch_attempt(_ATTEMPT, dispatcher) is AttemptState.PENDING
            and dispatcher.calls == 1 and not dispatcher.launches, "safe_retry",
        )
        dispatcher.fail_before_accept = False
        dispatcher.fail_after_accept = True
        _check(
            scheduler.dispatch_attempt(_ATTEMPT, dispatcher) is AttemptState.UNKNOWN,
            "ambiguous_launch",
        )
        _check(
            scheduler.reconcile_attempt(_ATTEMPT, dispatcher) is AttemptState.DISPATCHED
            and dispatcher.calls == 2 and len(dispatcher.launches) == 1, "observe_without_relaunch",
        )
        _finish_attempt(scheduler, dispatcher)
        before = database.fetch_one("attempts", _ATTEMPT)
        current = scheduler.apply_callback(
            _ATTEMPT, external_handle=f"fake:{_ATTEMPT}", status=LaunchStatus.SUCCEEDED
        )
        after = database.fetch_one("attempts", _ATTEMPT)
        job = database.fetch_one("jobs", job_id)
        _check(
            current is AttemptState.SUCCEEDED and before == after
            and job is not None and job["state"] == "dispatched",
            "duplicate_callback_or_job_tracking",
        )
        _must_deny(
            ErrorCode.INVALID_TRANSITION,
            lambda: scheduler.apply_callback(
                _ATTEMPT, external_handle=f"fake:{_ATTEMPT}", status=LaunchStatus.RUNNING
            ),
        )


def _denial(directory):
    scm = LocalScm()
    scm.set_head("fixture", "fixture-ref", _BASE)
    publisher = FakePublisher(scm)
    _must_deny(
        ErrorCode.POLICY_FAILED,
        lambda: publisher.publish(PublishRequest(_REVIEWED, _BASE, "fixture", "fixture-ref", False)),
    )
    _check(scm.current_head("fixture", "fixture-ref") == _BASE, "unapproved_head_unchanged")
    scm.set_head("fixture", "fixture-ref", "fixture-drift")
    _must_deny(
        ErrorCode.TARGET_DRIFT,
        lambda: publisher.publish(
            PublishRequest(_REVIEWED, _BASE, "fixture", "fixture-ref", True,
                           reviewer_actor_id=_REVIEWER, approval_id="fixture-approval")
        ),
    )
    _check(scm.current_head("fixture", "fixture-ref") == "fixture-drift", "drifted_head_unchanged")
    artifacts = LocalArtifactStore(directory / "artifacts")
    _must_deny(ErrorCode.ARTIFACT_MISSING, lambda: artifacts.get_bytes("0" * 64))


_SCENARIOS = {
    "owner_task_to_reviewed_publish": _happy_path,
    "dispatch_retry_and_reconcile": _recovery,
    "publish_and_artifact_denials": _denial,
}


def run_owner_e2e() -> dict[str, object]:
    """Run the fixed pack; report only scenario names and sanitized outcomes."""
    results = []
    for name, run in _SCENARIOS.items():
        try:
            with TemporaryDirectory(prefix="mandor-owner-e2e-") as directory:
                run(Path(directory))
        except _FixtureFailure as error:
            results.append({"scenario": name, "status": "failed", "reason": str(error)})
        except Exception:  # noqa: BLE001 - exception details are never owner evidence
            results.append({"scenario": name, "status": "failed", "reason": "unexpected_error"})
        else:
            results.append({"scenario": name, "status": "passed"})
    return {
        "schema_version": 1,
        "evidence": "synthetic-only",
        "passed": all(result["status"] == "passed" for result in results),
        "scenarios": results,
    }


def main() -> int:
    if sys.argv[1:]:
        print("This fixture command accepts no arguments.", file=sys.stderr)
        return 2
    report = run_owner_e2e()
    print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
