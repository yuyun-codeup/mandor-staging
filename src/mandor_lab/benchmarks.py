"""Deterministic local/fake benchmark harnesses.

These benchmarks are bounded and self-contained. They never contact a provider,
use credentials, or mutate canonical application state. Results are
automated-local evidence only and must not be used as staging or production
SLO evidence.
"""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BenchmarkConfig:
    """Bounded inputs for a deterministic local benchmark run."""

    workers: int = 2
    operations_per_worker: int = 2
    artifact_bytes_per_operation: int = 128
    run_id: str = "local-benchmark"
    commit_sha: str = "unknown"

    def __post_init__(self) -> None:
        if not 1 <= self.workers <= 32:
            raise ValueError("workers must be between 1 and 32")
        if not 1 <= self.operations_per_worker <= 256:
            raise ValueError("operations_per_worker is out of bounds")
        if not 0 <= self.artifact_bytes_per_operation <= 1_048_576:
            raise ValueError("artifact_bytes_per_operation is out of bounds")
        if not self.run_id.strip():
            raise ValueError("run_id must be non-empty")
        if not self.commit_sha.strip():
            raise ValueError("commit_sha must be non-empty")

    @property
    def operations(self) -> int:
        return self.workers * self.operations_per_worker


@dataclass(frozen=True)
class BenchmarkReport:
    """Aggregate, redacted results from one local/fake benchmark run."""

    mode: str
    evidence_class: str
    run_id: str
    commit_sha: str
    operations: int
    successful_writes: int
    lock_conflicts: int
    retries: int
    elapsed_ms: float
    queue_latency_ms: float
    recovery_time_ms: float
    artifact_bytes: int
    event_rate_per_second: float
    artifact_throughput_bytes_per_second: float

    def safe_dict(self) -> dict[str, object]:
        """Return an aggregate record with no raw payload or secret fields."""

        return {
            "mode": self.mode,
            "evidence_class": self.evidence_class,
            "run_id": self.run_id,
            "commit_sha": self.commit_sha,
            "operations": self.operations,
            "successful_writes": self.successful_writes,
            "lock_conflicts": self.lock_conflicts,
            "retries": self.retries,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "queue_latency_ms": round(self.queue_latency_ms, 3),
            "recovery_time_ms": round(self.recovery_time_ms, 3),
            "artifact_bytes": self.artifact_bytes,
            "event_rate_per_second": round(self.event_rate_per_second, 3),
            "artifact_throughput_bytes_per_second": round(
                self.artifact_throughput_bytes_per_second, 3
            ),
        }


class SQLiteContentionBenchmark:
    """Run a bounded SQLite contention rehearsal against a temporary database.

    Each operation intentionally creates one writer conflict, then retries after
    the holder rolls back. This gives a repeatable local failure/recovery path
    while keeping the database isolated and disposable.
    """

    def run(self, config: BenchmarkConfig | None = None) -> BenchmarkReport:
        settings = config or BenchmarkConfig()
        started = time.perf_counter_ns()
        lock_conflicts = 0
        retries = 0
        successful_writes = 0
        queue_latency_ns = 0
        recovery_time_ns = 0

        with tempfile.TemporaryDirectory(prefix="mandor-benchmark-") as directory:
            database = Path(directory) / "benchmark.sqlite3"
            self._initialize(database)
            for worker_index in range(settings.workers):
                for operation_index in range(settings.operations_per_worker):
                    operation_started = time.perf_counter_ns()
                    holder = sqlite3.connect(database, timeout=0.0)
                    contender = sqlite3.connect(database, timeout=0.0)
                    try:
                        holder.execute("BEGIN IMMEDIATE")
                        holder.execute(
                            "INSERT INTO writes(worker, operation, digest) VALUES (?, ?, ?)",
                            (
                                worker_index,
                                operation_index,
                                self._digest(settings, worker_index, operation_index),
                            ),
                        )
                        try:
                            contender.execute("BEGIN IMMEDIATE")
                        except sqlite3.OperationalError as error:
                            if "locked" not in str(error).lower():
                                raise
                            lock_conflicts += 1
                        else:
                            raise AssertionError("contention rehearsal did not conflict")
                        holder.rollback()

                        retry_started = time.perf_counter_ns()
                        contender.execute("BEGIN IMMEDIATE")
                        contender.execute(
                            "INSERT INTO writes(worker, operation, digest) VALUES (?, ?, ?)",
                            (
                                worker_index,
                                operation_index,
                                self._digest(settings, worker_index, operation_index),
                            ),
                        )
                        contender.commit()
                        retry_finished = time.perf_counter_ns()
                        successful_writes += 1
                        retries += 1
                        recovery_time_ns += retry_finished - retry_started
                        queue_latency_ns += retry_finished - operation_started
                    finally:
                        holder.close()
                        contender.close()

        elapsed_ns = max(time.perf_counter_ns() - started, 1)
        artifact_bytes = settings.operations * settings.artifact_bytes_per_operation
        elapsed_seconds = elapsed_ns / 1_000_000_000
        return BenchmarkReport(
            mode="local/fake",
            evidence_class="automated-local",
            run_id=settings.run_id,
            commit_sha=settings.commit_sha,
            operations=settings.operations,
            successful_writes=successful_writes,
            lock_conflicts=lock_conflicts,
            retries=retries,
            elapsed_ms=elapsed_ns / 1_000_000,
            queue_latency_ms=queue_latency_ns / 1_000_000,
            recovery_time_ms=recovery_time_ns / 1_000_000,
            artifact_bytes=artifact_bytes,
            event_rate_per_second=successful_writes / elapsed_seconds,
            artifact_throughput_bytes_per_second=artifact_bytes / elapsed_seconds,
        )

    @staticmethod
    def _initialize(database: Path) -> None:
        connection = sqlite3.connect(database, timeout=0.0)
        try:
            connection.execute(
                """
                CREATE TABLE writes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    worker INTEGER NOT NULL,
                    operation INTEGER NOT NULL,
                    digest TEXT NOT NULL
                )
                """
            )
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _digest(config: BenchmarkConfig, worker: int, operation: int) -> str:
        payload = (
            f"{config.run_id}:{config.commit_sha}:{worker}:{operation}:"
            f"{config.artifact_bytes_per_operation}"
        ).encode()
        return hashlib.sha256(payload).hexdigest()
