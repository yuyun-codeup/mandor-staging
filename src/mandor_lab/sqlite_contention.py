"""Bounded real-writer SQLite rehearsal on a database created and discarded by the driver."""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import sqlite3
import stat
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from threading import Barrier, get_ident

from mandor_lab.dispatch_queue import DispatchAction, SQLiteDispatchQueue
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.scheduler import FakeDispatcher
from mandor_lab.storage.sqlite import SQLiteStore

_WRITER_COUNTS = (1, 2, 4, 8, 16)
_MAX_OPERATIONS = 16
_MAX_SECONDS = 20
_BUSY_WAIT_MS = 10
_MAX_RETRIES = 16
_MAX_REPORT_BYTES = 64 * 1024
_TEARDOWN_GRACE_SECONDS = 0.25
_WORK = "fixture-writers"
_RECOVERY = "fixture-recovery"
_CLAIM_TTL = timedelta(minutes=1)


class RehearsalError(RuntimeError):
    """A bounded, non-sensitive driver failure."""


@dataclass(frozen=True)
class ContentionConfig:
    """Only counts and a deadline; no fixture/data locations or provider references."""

    counts: tuple[int, ...] = _WRITER_COUNTS
    operations_per_writer: int = 2
    timeout_seconds: int = 10

    def __post_init__(self) -> None:
        if (
            type(self.counts) is not tuple or not self.counts
            or any(type(n) is not int or n not in _WRITER_COUNTS for n in self.counts)
            or tuple(sorted(set(self.counts))) != self.counts
        ):
            raise ValueError("select ordered, unique writer counts from 1, 2, 4, 8, 16")
        if type(self.operations_per_writer) is not int or not 1 <= self.operations_per_writer <= _MAX_OPERATIONS:
            raise ValueError("operations per writer are outside the local fixture limit")
        if type(self.timeout_seconds) is not int or not 1 <= self.timeout_seconds <= _MAX_SECONDS:
            raise ValueError("timeout is outside the local fixture limit")


@dataclass
class _Timing:
    latencies_ns: list[int] = field(default_factory=list)
    busy: int = 0
    retried: int = 0


def _seconds_left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise RehearsalError("time_budget_exceeded")
    return left


def _cycle(operation, timing: _Timing, deadline: float):
    """Measure latency includes busy waits and explicit retries; not wall-clock hold time."""
    start = time.perf_counter_ns()
    for n in range(_MAX_RETRIES + 1):
        _seconds_left(deadline)
        try:
            result = operation()
        except sqlite3.OperationalError as error:
            code = (getattr(error, "sqlite_errorcode", 0) or 0) & 0xFF
            if code not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            timing.busy += 1
            if n >= _MAX_RETRIES:
                raise RehearsalError("busy_retry_budget_exhausted") from None
            time.sleep(min(_seconds_left(deadline), (n + 1) / 1000))
            timing.retried += 1
        else:
            timing.latencies_ns.append(time.perf_counter_ns() - start)
            return result
    raise RehearsalError("unreachable_retry_state")


def _percentiles(samples: list[int]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        label: round(ordered[math.ceil(len(ordered) * fraction) - 1] / 1_000_000, 6)
        for label, fraction in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99))
    }


def _seed_project(store: SQLiteStore, project: str, steps: int) -> None:
    store.create_project(project, "Disposable fixture")
    store.create_task(f"{project}-task", project, "Synthetic task")
    store.create_run(f"{project}-run", project, f"{project}-task", state="running")
    for index in range(steps):
        store.create_step(f"{project}-step-{index}", project, f"{project}-run", state="ready")


def _enqueue(queue: SQLiteDispatchQueue, index: int, now: datetime):
    project = queue.project_id
    return queue.enqueue(
        run_id=f"{project}-run", step_id=f"{project}-step-{index}", runner_id="fixture-runner",
        actor_id="fixture-actor", attempt_id=f"{project}-attempt-{index}",
        idempotency_key=f"fixture-enqueue-{index}", now=now,
    )


def _timed_writer(store, writer, operations, barrier, now, deadline):
    queue = SQLiteDispatchQueue(store, project_id=_WORK, owner_id=f"fixture-writer-{writer}")
    timing = _Timing()
    claims, expected_attempts = [], []
    try:
        for round_number in range(operations):
            index = writer * operations + round_number
            barrier.wait(_seconds_left(deadline))
            enqueue = partial(_enqueue, queue, index, now)
            original = _cycle(enqueue, timing, deadline)
            replay = _cycle(enqueue, timing, deadline)
            if original != replay:
                raise RehearsalError("enqueue_replay_mismatch")
            expected_attempts.append(original.attempt_id)
            # Every thread has a due row before this round's concurrent claim.
            barrier.wait(_seconds_left(deadline))
            claimed = _cycle(
                lambda: queue.claim(limit=1, now=now, ttl=_CLAIM_TTL), timing, deadline,
            )
            if len(claimed) != 1 or claimed[0].project_id != _WORK:
                raise RehearsalError("claim_scope_or_count_mismatch")
            claims.append(claimed[0].job_id)
    except BaseException:
        barrier.abort()
        raise
    return get_ident(), timing, claims, expected_attempts


def _initial_claim(path: Path, workload: int):
    with SQLiteStore.open(path) as seed:
        _seed_project(seed, _WORK, workload)
        _seed_project(seed, _RECOVERY, 1)
        old = SQLiteDispatchQueue(seed, project_id=_RECOVERY, owner_id="fixture-stopped")
        historical = datetime.now(UTC) - timedelta(minutes=10)
        scheduled = _enqueue(old, 0, historical)
        claims = old.claim(limit=1, now=historical, ttl=_CLAIM_TTL)
        if len(claims) != 1:
            raise RehearsalError("recovery_seed_missing_claim")
        return claims[0], scheduled.lease.fencing_token


class _CountingFixture(FakeDispatcher):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def launch(self, **kwargs):
        self.calls += 1
        return super().launch(**kwargs)


def _reopen_and_recover(path, old_claim, old_attempt_fence, expected_attempts, expected_claims, deadline):
    start = time.perf_counter_ns()
    _seconds_left(deadline)
    with SQLiteStore.open(path) as store:
        with store.transaction() as con:
            observed = {
                table: con.execute(f"SELECT count(*) FROM {table} WHERE project_id = ?", (_WORK,))
                .fetchone()[0]
                for table in ("attempts", "jobs", "outbox_events", "audit_records")
            }
            stored_attempts = {
                row[0] for row in con.execute("SELECT attempt_id FROM attempts WHERE project_id = ?", (_WORK,))
            }
            leased_jobs = {
                row[0] for row in con.execute(
                    "SELECT job_id FROM jobs WHERE project_id = ? AND fencing_token = 1", (_WORK,)
                )
            }
            untouched = con.execute(
                "SELECT count(*) FROM jobs WHERE project_id = ? AND fencing_token = ?", (_RECOVERY, old_claim.fence),
            ).fetchone()[0] == 1
        current = SQLiteDispatchQueue(store, project_id=_RECOVERY, owner_id="fixture-restarted")
        stale = SQLiteDispatchQueue(store, project_id=_RECOVERY, owner_id=old_claim.owner_id)
        now = datetime.now(UTC)
        recovered = current.claim(limit=1, now=now, ttl=_CLAIM_TTL)
        if len(recovered) != 1:
            raise RehearsalError("expired_claim_not_recovered")
        claim = recovered[0]
        fake = _CountingFixture()
        stale_denied = False
        try:
            stale.perform_fake(old_claim, fake)
        except DomainError as error:
            if error.code is not ErrorCode.LEASE_LOST:
                raise
            stale_denied = True
        state = current.perform_fake(claim, fake) if stale_denied else AttemptState.UNKNOWN
        ack_now = datetime.now(UTC)
        first = current.acknowledge(claim, idempotency_key="fixture-recovery-ack", now=ack_now)
        replay = current.acknowledge(claim, idempotency_key="fixture-recovery-ack", now=ack_now)
        attempt = store.fetch_one("attempts", claim.attempt_id)
        _seconds_left(deadline)
    work_count = len(expected_attempts)
    recovery = {
        "expired_job_reclaimed": claim.job_id == old_claim.job_id and claim.fence > old_claim.fence,
        "expired_attempt_fence_advanced": attempt is not None and int(attempt["fencing_token"]) > old_attempt_fence,
        "stale_worker_denied": stale_denied,
        "dispatch_confirmed": state is AttemptState.DISPATCHED and claim.action is DispatchAction.DISPATCH,
        "ack_replayed": not first.replayed and replay.replayed and first.state == replay.state == "dispatched",
        "isolated_recovery_project": untouched,
        "fake_launch_calls": fake.calls,
        "fake_acceptances": len(fake.launches),
        "elapsed_ms": round((time.perf_counter_ns() - start) / 1_000_000, 6),
    }
    counts_ok = (
        all(count == work_count for count in observed.values())
        and stored_attempts == set(expected_attempts) and leased_jobs == set(expected_claims)
        and len(set(expected_attempts)) == work_count
    )
    return recovery, observed, counts_ok


def _window(path: Path, writers: int, operations: int, deadline: float) -> dict:
    expected = writers * operations
    old_claim, old_attempt_fence = _initial_claim(path, expected)
    now = datetime.now(UTC)
    with ExitStack() as resources:
        stores = [resources.enter_context(SQLiteStore.open(path)) for _ in range(writers)]
        ids = {id(store._connection) for store in stores}
        for store in stores:
            with store.transaction() as con:
                con.execute(f"PRAGMA busy_timeout = {_BUSY_WAIT_MS}")
        barrier = Barrier(writers)
        pool = resources.enter_context(ThreadPoolExecutor(max_workers=writers))
        work = [
            pool.submit(_timed_writer, store, writer, operations, barrier, now, deadline)
            for writer, store in enumerate(stores)
        ]
        results = [future.result(timeout=_seconds_left(deadline)) for future in work]
    threads = len({thread for thread, _, _, _ in results})
    samples = [sample for _, timing, _, _ in results for sample in timing.latencies_ns]
    claims = [claim for _, _, claimed, _ in results for claim in claimed]
    expected_attempts = [attempt for _, _, _, attempts in results for attempt in attempts]
    duplicates = len(claims) - len(set(claims))
    recovery, observed, counts_ok = _reopen_and_recover(
        path, old_claim, old_attempt_fence, expected_attempts, claims, deadline,
    )
    recovered = all(value for value in recovery.values() if type(value) is bool)
    passed = (
        recovered and recovery["fake_acceptances"] == recovery["fake_launch_calls"] == 1
        and threads == len(ids) == writers and len(samples) == 3 * expected
        and len(claims) == expected and duplicates == 0 and counts_ok
    )
    return {
        "writers": writers, "writer_threads": threads, "writer_connections": len(ids),
        "logical_operations": len(samples), "latency_ms": _percentiles(samples),
        "busy_timeout_ms": _BUSY_WAIT_MS, "lock_busy_events": sum(t.busy for _, t, _, _ in results),
        "explicit_retries": sum(t.retried for _, t, _, _ in results),
        "claimed_jobs": len(claims), "duplicate_claims": duplicates,
        "duplicate_or_missing_mutation": not counts_ok, "persisted_workload_rows": observed,
        "recovery": recovery, "passed": passed,
    }


def _isolated_worker(root: str, config: ContentionConfig, deadline: float) -> None:
    try:
        windows = [
            _window(Path(root) / f"fixture-{count}.sqlite", count, config.operations_per_writer, deadline)
            for count in config.counts
        ]
        report = {
            "schema_version": 1, "evidence": "automated-local", "mode": "concurrent-disposable-sqlite",
            "operations_per_writer": config.operations_per_writer, "timeout_seconds": config.timeout_seconds,
            "passed": all(window["passed"] for window in windows), "windows": windows,
        }
    except RehearsalError as error:
        report = {"error": str(error)}
    except Exception:  # noqa: BLE001 - paths, payloads, and exception details do not leave the fixture
        report = {"error": "unexpected_local_rehearsal_failure"}
    payload = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > _MAX_REPORT_BYTES:
        payload = b'{"error":"worker_report_unavailable"}'
    temporary = Path(root) / "report.json.partial"
    try:
        with temporary.open("xb") as destination:
            destination.write(payload)
        temporary.replace(Path(root) / "report.json")
    except OSError:
        # Missing report is handled by the parent without exposing paths.
        return


def _read_report(directory: str) -> dict:
    report_path = Path(directory) / "report.json"
    try:
        info = report_path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_REPORT_BYTES:
            raise RehearsalError("worker_report_unavailable")
        with report_path.open("rb") as source:
            payload = source.read(_MAX_REPORT_BYTES + 1)
        if len(payload) > _MAX_REPORT_BYTES:
            raise RehearsalError("worker_report_unavailable")
        report = json.loads(payload)
    except (OSError, ValueError):
        raise RehearsalError("worker_report_unavailable") from None
    if type(report) is not dict:
        raise RehearsalError("worker_report_unavailable")
    return report


def _stop(process) -> None:
    if process.is_alive():
        process.terminate()
        process.join(_TEARDOWN_GRACE_SECONDS)
        if process.is_alive():
            process.kill()
            process.join(_TEARDOWN_GRACE_SECONDS)
    if process.is_alive():
        raise RehearsalError("worker_teardown_incomplete")


def run_contention(config: ContentionConfig | None = None) -> dict:
    """Run the bounded driver under a watchdog; callers cannot select its database."""
    settings = config if config is not None else ContentionConfig()
    if type(settings) is not ContentionConfig:
        raise TypeError("expected an exact local contention fixture configuration")
    context = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory(prefix="mandor-sqlite-writers-") as directory:
        deadline = time.monotonic() + settings.timeout_seconds
        process = context.Process(target=_isolated_worker, args=(directory, settings, deadline))
        started = False
        try:
            process.start()
            started = True
            process.join(_seconds_left(deadline))
            if process.is_alive():
                raise RehearsalError("time_budget_exceeded")
            if process.exitcode != 0:
                raise RehearsalError("worker_report_unavailable")
            # No reads while the child can write or before the watchdog has joined it.
            report = _read_report(directory)
            if "error" in report:
                raise RehearsalError(report["error"])
            return report
        finally:
            if started:
                _stop(process)
            process.close()


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("only bounded writer counts, iterations and time budgets are accepted")


def main() -> int:
    parser = _ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--ci", action="store_true", help="fixed short five-window matrix")
    parser.add_argument("--writers", type=int, choices=_WRITER_COUNTS, help="one window; default all five")
    parser.add_argument("--operations-per-writer", type=int)
    parser.add_argument("--timeout-seconds", type=int)
    try:
        args = parser.parse_args()
        if args.ci and any(item is not None for item in (
            args.writers, args.operations_per_writer, args.timeout_seconds,
        )):
            raise ValueError("CI settings cannot be overridden")
        settings = ContentionConfig(
            (args.writers,) if args.writers is not None else _WRITER_COUNTS,
            args.operations_per_writer if args.operations_per_writer is not None else 2,
            args.timeout_seconds if args.timeout_seconds is not None else 10,
        )
    except ValueError:
        print("Invalid local contention fixture arguments.", file=sys.stderr)
        return 2
    try:
        results = run_contention(settings)
    except RehearsalError as error:
        print(json.dumps({"evidence": "automated-local", "passed": False, "error": str(error)}))
        return 1
    except Exception:  # noqa: BLE001 - suppress setup/runtime details from the owner report
        print(json.dumps({"evidence": "automated-local", "passed": False, "error": "driver_unavailable"}))
        return 1
    print(json.dumps(results, sort_keys=True))
    return 0 if results["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
