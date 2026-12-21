from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

from mandor_lab.dispatch_queue import DispatchAction, SQLiteDispatchQueue
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.scheduler import FakeDispatcher, LaunchStatus
from mandor_lab.storage.sqlite import SQLiteStore

TTL = timedelta(seconds=30)


def provision(store, project, name):
    store.create_task(f"task-{name}", project, "Synthetic dispatch task")
    store.create_run(f"run-{name}", project, f"task-{name}", state="running")
    store.create_step(f"step-{name}", project, f"run-{name}", state="ready")


def queue(store, project="sample", owner="worker-a"):
    return SQLiteDispatchQueue(store, project_id=project, owner_id=owner)


def enqueue(local, name, now, **changes):
    return local.enqueue(**{
        "run_id": f"run-{name}", "step_id": f"step-{name}", "runner_id": "fake",
        "actor_id": "fixture", "idempotency_key": f"enqueue-{name}",
        "attempt_id": f"attempt-{name}", "now": now, **changes,
    })


def test_due_claim_is_bounded_ordered_scoped_and_atomic(tmp_path):
    path = tmp_path / "claim.sqlite"
    now = datetime.now(UTC).replace(microsecond=0)
    with SQLiteStore.open(path) as store, SQLiteStore.open(path) as other:
        for scope in ("sample", "other"):
            store.create_project(scope, scope)
        for scope, label, due in (
            ("sample", "b", now), ("sample", "a", now),
            ("sample", "older", now - timedelta(microseconds=1)),
            ("sample", "future", now + timedelta(microseconds=1)),
            ("other", "isolated", now),
        ):
            provision(store, scope, label)
            enqueue(queue(store, scope), label, now, scheduled_at=due)
        store.create_job("unrelated-job", "sample", kind="unrelated", scheduled_at=now)

        local, second = queue(store), queue(other, owner="worker-b")
        for bad in (0, -1, 33, True):
            with pytest.raises(ValueError, match="1 to 32"):
                local.claim(limit=bad, now=now, ttl=TTL)
        with pytest.raises(ValueError, match="positive"):
            local.claim(limit=1, now=now, ttl=timedelta(0))
        with pytest.raises(DomainError) as missing:
            queue(other, "missing").claim(limit=1, now=now, ttl=TTL)
        assert missing.value.code is ErrorCode.NOT_FOUND
        with pytest.raises(DomainError) as cross:
            enqueue(queue(other, "other"), "a", now)
        assert cross.value.code is ErrorCode.NOT_FOUND
        claims = local.claim(limit=2, now=now, ttl=TTL)
        assert [item.attempt_id for item in claims] == ["attempt-older", "attempt-a"]
        assert all(item.action is DispatchAction.DISPATCH and item.fence == 1 for item in claims)
        assert [item.attempt_id for item in second.claim(limit=32, now=now, ttl=TTL)] == ["attempt-b"]
        assert not local.claim(limit=32, now=now, ttl=TTL)
        assert store.fetch_one("jobs", "unrelated-job")["lease_id"] is None
        assert store.fetch_one("jobs", "dispatch:attempt-isolated")["fencing_token"] == 1
        assert [item.attempt_id for item in second.claim(
            limit=32, now=now + timedelta(microseconds=1), ttl=TTL,
        )] == ["attempt-future"]
        isolated = queue(other, "other", "worker-b").claim(limit=1, now=now, ttl=TTL)
        assert [item.attempt_id for item in isolated] == ["attempt-isolated"]


def test_two_concurrent_connections_never_claim_the_same_dispatch(tmp_path):
    path = tmp_path / "concurrent.sqlite"
    now = datetime.now(UTC)
    with SQLiteStore.open(path) as store:
        store.create_project("sample", "Fixture")
        provision(store, "sample", "once")
        enqueue(queue(store), "once", now)
    barrier = Barrier(2)

    def claim(owner):
        with SQLiteStore.open(path) as current:
            barrier.wait(timeout=10)
            return queue(current, owner=owner).claim(limit=1, now=now, ttl=TTL)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(claim, ("one", "two"))
    assert sorted((len(a), len(b))) == [0, 1]
    winner = (a or b)[0]
    assert winner.attempt_id == "attempt-once" and winner.fence == 1


def test_restart_reclaims_expired_fence_and_replays_enqueue_and_ack(tmp_path):
    path = tmp_path / "recovery.sqlite"
    now = datetime.now(UTC)
    with SQLiteStore.open(path) as initial:
        initial.create_project("sample", "Fixture")
        initial.create_project("other", "Other fixture")
        provision(initial, "sample", "retry")
        original = queue(initial)
        scheduled = enqueue(original, "retry", now, scheduled_at=now)
        old = original.claim(limit=1, now=now, ttl=TTL)[0]
        dispatcher = FakeDispatcher()
        dispatcher.fail_before_accept = True
        assert original.perform_fake(old, dispatcher) is AttemptState.PENDING
        first = original.acknowledge(old, idempotency_key="ack-first", now=now)
        assert first.state == "retry" and not first.replayed
        row = initial.fetch_one("jobs", old.job_id)
        replay = original.acknowledge(old, idempotency_key="ack-first", now=now)
        assert replay.replayed and replay.state == first.state
        assert dict(initial.fetch_one("jobs", old.job_id)) == dict(row)

    with SQLiteStore.open(path) as restarted, SQLiteStore.open(path) as previous:
        local = queue(restarted, owner="worker-b")
        assert enqueue(local, "retry", now, scheduled_at=now).job_id == scheduled.job_id
        for diff in ({"runner_id": "another"}, {"scheduled_at": now + TTL}):
            with pytest.raises(DomainError) as clash:
                enqueue(local, "retry", now, **diff)
            assert clash.value.code is ErrorCode.CONFLICT
        assert not local.claim(limit=1, now=now + TTL - timedelta(microseconds=1), ttl=TTL)
        new = local.claim(limit=1, now=now + TTL, ttl=TTL)[0]
        assert (new.lease_id, new.fence, new.owner_id) == (old.lease_id, old.fence + 1, "worker-b")
        unchanged = dict(restarted.fetch_one("jobs", new.job_id))
        for wrong_queue, wrong_claim, when, key in (
            (queue(previous), old, now + TTL, "ack-first"),
            (local, replace(new, fence=old.fence), now + TTL, "bad-fence"),
            (local, replace(new, lease_id="incorrect"), now + TTL, "bad-lease"),
            (local, replace(new, attempt_id="incorrect"), now + TTL, "bad-attempt"),
            (local, replace(new, owner_id="incorrect"), now + TTL, "bad-owner"),
            (queue(previous, "other", "worker-b"), new, now + TTL, "bad-scope"),
            (local, new, now + 2 * TTL, "expired"),
        ):
            with pytest.raises(DomainError) as rejected:
                wrong_queue.acknowledge(wrong_claim, idempotency_key=key, now=when)
            assert rejected.value.code is ErrorCode.LEASE_LOST
        assert dict(restarted.fetch_one("jobs", new.job_id)) == unchanged
        done = local.acknowledge(new, idempotency_key="ack-retry", now=now + TTL)
        assert not done.replayed and done.state == "retry"
        with restarted.transaction() as sql:
            assert sql.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
            assert sql.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1
            assert sql.execute("SELECT COUNT(*) FROM outbox_events").fetchone()[0] == 1
            assert sql.execute(
                "SELECT COUNT(*) FROM idempotency_records WHERE command_name = 'local_dispatch_ack'"
            ).fetchone()[0] == 2


class CountingDispatcher(FakeDispatcher):
    def __init__(self):
        super().__init__()
        self.launch_calls = 0
        self.observe_calls = 0
        self.observation_available = False

    def launch(self, **kwargs):
        self.launch_calls += 1
        return super().launch(**kwargs)

    def observe(self, **kwargs):
        self.observe_calls += 1
        return super().observe(**kwargs) if self.observation_available else None


def test_reclaimed_unknown_dispatch_observes_only_even_when_result_missing(tmp_path):
    path = tmp_path / "unknown.sqlite"
    now = datetime.now(UTC)
    first_ttl = timedelta(milliseconds=2)
    dispatcher = CountingDispatcher()
    dispatcher.fail_after_accept = True
    with SQLiteStore.open(path) as store:
        store.create_project("sample", "Fixture")
        provision(store, "sample", "ambiguous")
        local = queue(store)
        scheduled = enqueue(local, "ambiguous", now)
        first = local.claim(limit=1, now=now, ttl=TTL)[0]
        assert local.perform_fake(first, dispatcher) is AttemptState.UNKNOWN
        assert local.acknowledge(first, idempotency_key="ambiguous", now=now).state == "unknown"
        assert dispatcher.launch_calls == 1

    # An already expired job claim may be recreated on a new connection. The fake
    # represents the same external accepted launch; no real provider participates.
    second_at = now + TTL
    with SQLiteStore.open(path) as store:
        local = queue(store, owner="worker-b")
        second = local.claim(limit=1, now=second_at, ttl=first_ttl)[0]
        assert second.action is DispatchAction.RECONCILE
        assert local.perform_fake(second, dispatcher) is AttemptState.RECONCILING
        assert local.acknowledge(second, idempotency_key="observe-missing", now=second_at).state == "unknown"
        assert dispatcher.launch_calls == dispatcher.observe_calls == 1
        with store.transaction(immediate=True) as connection:
            connection.execute("UPDATE leases SET expires_at = ? WHERE lease_id = ?",
                               ((now - TTL).isoformat().replace("+00:00", "Z"), scheduled.lease.lease_id))

    with SQLiteStore.open(path) as store:
        local = queue(store, owner="worker-c")
        third_at = second_at + first_ttl
        third = local.claim(limit=1, now=third_at, ttl=TTL)[0]
        dispatcher.observation_available = True
        dispatcher.set_status(next(iter(dispatcher.launches)), LaunchStatus.SUCCEEDED)
        assert local.perform_fake(third, dispatcher) is AttemptState.SUCCEEDED
        receipt = local.acknowledge(third, idempotency_key="observe-found", now=third_at)
        assert receipt.state == "succeeded"
        attempt = store.fetch_one("attempts", scheduled.attempt_id)
        assert attempt["state"] == "succeeded" and attempt["fencing_token"] == 2
        assert dispatcher.launch_calls == 1 and dispatcher.observe_calls == 2
        assert not local.claim(limit=1, now=third_at + TTL, ttl=TTL)


def test_reclaimed_pending_dispatch_recovers_expired_attempt_before_success(tmp_path):
    path = tmp_path / "expired-attempt.sqlite"
    now = datetime.now(UTC)
    with SQLiteStore.open(path) as store:
        store.create_project("sample", "Fixture")
        provision(store, "sample", "expired")
        local = queue(store)
        past = now - timedelta(minutes=6)
        enqueued = enqueue(local, "expired", past)
        first = local.claim(limit=1, now=past, ttl=TTL)[0]
    dispatcher = CountingDispatcher()
    with SQLiteStore.open(path) as store:
        retry = queue(store, owner="worker-b")
        replacement = retry.claim(limit=1, now=now, ttl=TTL)[0]
        assert replacement.fence == first.fence + 1
        assert retry.perform_fake(replacement, dispatcher) is AttemptState.DISPATCHED
        assert retry.acknowledge(replacement, idempotency_key="ack", now=now).state == "dispatched"
        attempt = store.fetch_one("attempts", enqueued.attempt_id)
        assert attempt["fencing_token"] == 2 and dispatcher.launch_calls == 1


def test_job_fence_rollover_between_prepare_and_dispatch_never_launches(tmp_path, monkeypatch):
    path = tmp_path / "rollover.sqlite"
    now = datetime.now(UTC)
    with SQLiteStore.open(path) as store, SQLiteStore.open(path) as second:
        store.create_project("sample", "Fixture")
        provision(store, "sample", "race")
        local, replacement = queue(store), queue(second, owner="worker-b")
        scheduled = enqueue(local, "race", now)
        first = local.claim(limit=1, now=now, ttl=TTL)[0]
        original_write = local.scheduler._set_attempt_state
        new_claims = []

        def roll_before_write(row, target, **kwargs):
            assert target is AttemptState.DISPATCHING
            new_claims.extend(replacement.claim(limit=1, now=now + TTL, ttl=TTL))
            return original_write(row, target, **kwargs)

        monkeypatch.setattr(local.scheduler, "_set_attempt_state", roll_before_write)
        dispatcher = CountingDispatcher()
        with pytest.raises(DomainError) as stale:
            local.perform_fake(first, dispatcher)
        assert stale.value.code is ErrorCode.LEASE_LOST
        assert store.fetch_one("attempts", scheduled.attempt_id)["state"] == "pending"
        assert len(new_claims) == 1 and dispatcher.launch_calls == 0
        assert replacement.perform_fake(new_claims[0], dispatcher) is AttemptState.DISPATCHED
        assert dispatcher.launch_calls == 1


def test_shared_fake_uses_distinct_keys_for_the_same_key_in_two_projects():
    now = datetime.now(UTC)
    dispatcher = CountingDispatcher()
    dispatcher.fail_after_accept = True
    with SQLiteStore.open() as one:
        for project in ("sample", "other"):
            one.create_project(project, project)
            provision(one, project, project)
            local = queue(one, project)
            enqueue(local, project, now, idempotency_key="same-retry-key")
            claim = local.claim(limit=1, now=now, ttl=TTL)[0]
            assert local.perform_fake(claim, dispatcher) is AttemptState.UNKNOWN
            assert local.acknowledge(claim, idempotency_key="ack", now=now).state == "unknown"
        assert {result.external_handle for result in dispatcher.launches.values()} == {
            "fake:attempt-sample", "fake:attempt-other",
        }
        assert dispatcher.launch_calls == 2
