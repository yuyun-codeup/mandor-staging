"""Bounded aggregate queue measurements safe for CI evidence."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import fmean

_SHA = re.compile(r"^[0-9a-f]{40,64}$")


def _identity(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError(f"{field} must be a bounded non-empty string")
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"{field} contains a control character")
    return value


@dataclass(frozen=True, slots=True)
class QueueMeasurement:
    run_id: str
    commit_sha: str
    queue_latency_ms: float
    event_rate_per_second: float
    artifact_throughput_bytes_per_second: float
    quota_pressure: float
    operations: int
    busy_errors: int
    p95_ms: float
    p99_ms: float
    evidence_class: str = "automated-local"

    def __post_init__(self) -> None:
        _identity(self.run_id, "run_id")
        if not _SHA.fullmatch(self.commit_sha):
            raise ValueError("commit_sha must be a full hexadecimal commit SHA")
        for field in (
            "queue_latency_ms",
            "event_rate_per_second",
            "artifact_throughput_bytes_per_second",
            "quota_pressure",
            "p95_ms",
            "p99_ms",
        ):
            value = getattr(self, field)
            if type(value) not in (int, float) or value < 0:
                raise ValueError(f"{field} must be non-negative")
        if self.p95_ms > self.p99_ms:
            raise ValueError("p95_ms cannot exceed p99_ms")
        for field in ("operations", "busy_errors"):
            value = getattr(self, field)
            if type(value) is not int or value < 0:
                raise ValueError(f"{field} must be a non-negative integer")
        if self.busy_errors > self.operations:
            raise ValueError("busy_errors cannot exceed operations")
        if not 0 <= self.quota_pressure <= 1:
            raise ValueError("quota_pressure must be between zero and one")
        if self.evidence_class not in {"automated-local", "synthetic-only"}:
            raise ValueError("evidence_class is restricted to safe local classes")

    @property
    def busy_rate(self) -> float:
        return self.busy_errors / self.operations if self.operations else 0.0

    def safe_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "commit_sha": self.commit_sha,
            "queue_latency_ms": round(self.queue_latency_ms, 6),
            "event_rate_per_second": round(self.event_rate_per_second, 6),
            "artifact_throughput_bytes_per_second": round(
                self.artifact_throughput_bytes_per_second, 6
            ),
            "quota_pressure": round(self.quota_pressure, 6),
            "operations": self.operations,
            "busy_errors": self.busy_errors,
            "busy_rate": round(self.busy_rate, 9),
            "p95_ms": round(self.p95_ms, 6),
            "p99_ms": round(self.p99_ms, 6),
            "evidence_class": self.evidence_class,
            "not_staging_evidence": True,
        }


@dataclass(frozen=True, slots=True)
class QueueMeasurementReport:
    """Aggregate-only report; raw payloads, paths, and secrets never enter it."""

    run_id: str
    commit_sha: str
    samples: int
    queue_latency_ms: float
    event_rate_per_second: float
    artifact_throughput_bytes_per_second: float
    quota_pressure: float
    operations: int
    busy_errors: int
    p95_ms: float
    p99_ms: float
    evidence_class: str

    @classmethod
    def from_samples(cls, samples: Iterable[QueueMeasurement]) -> QueueMeasurementReport:
        values = tuple(samples)
        if not values or len(values) > 256:
            raise ValueError("report requires one to 256 bounded samples")
        first = values[0]
        if any(
            sample.commit_sha != first.commit_sha or sample.run_id != first.run_id
            for sample in values
        ):
            raise ValueError("all samples must share run_id and commit_sha")
        return cls(
            run_id=first.run_id,
            commit_sha=first.commit_sha,
            samples=len(values),
            queue_latency_ms=fmean(item.queue_latency_ms for item in values),
            event_rate_per_second=fmean(item.event_rate_per_second for item in values),
            artifact_throughput_bytes_per_second=fmean(
                item.artifact_throughput_bytes_per_second for item in values
            ),
            quota_pressure=max(item.quota_pressure for item in values),
            operations=sum(item.operations for item in values),
            busy_errors=sum(item.busy_errors for item in values),
            p95_ms=max(item.p95_ms for item in values),
            p99_ms=max(item.p99_ms for item in values),
            evidence_class=(
                "synthetic-only"
                if any(item.evidence_class == "synthetic-only" for item in values)
                else "automated-local"
            ),
        )

    def safe_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "commit_sha": self.commit_sha,
            "samples": self.samples,
            "queue_latency_ms": round(self.queue_latency_ms, 6),
            "event_rate_per_second": round(self.event_rate_per_second, 6),
            "artifact_throughput_bytes_per_second": round(
                self.artifact_throughput_bytes_per_second, 6
            ),
            "quota_pressure": round(self.quota_pressure, 6),
            "operations": self.operations,
            "busy_errors": self.busy_errors,
            "busy_rate": round(self.busy_errors / self.operations, 9)
            if self.operations
            else 0.0,
            "p95_ms": round(self.p95_ms, 6),
            "p99_ms": round(self.p99_ms, 6),
            "evidence_class": self.evidence_class,
            "not_staging_evidence": True,
            "raw_payloads_included": False,
            "secrets_included": False,
        }

    def fingerprint(self) -> str:
        """Return a bounded audit fingerprint, not the source data."""
        encoded = repr(self.safe_dict()).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()
