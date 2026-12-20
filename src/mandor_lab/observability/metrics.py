"""Bounded in-process metrics for the local observability slice.

The collector is intentionally dependency-free.  It records only approved
metric names and redacted, low-cardinality labels; a future exporter can read
the immutable snapshot without becoming a source of canonical state.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from mandor_lab.observability.redaction import redact

_ALLOWED_NAMES = {
    "latency_ms",
    "contention_total",
    "lease_expiry_total",
    "retry_total",
    "unknown_total",
    "outbox_pending",
    "outbox_lag_seconds",
    "artifact_missing_total",
    "provider_error_total",
    "quota_exhausted_total",
    "slo_breach_total",
}
_MAX_LABEL_LENGTH = 64
_MAX_SAMPLES = 1000
_ALLOWED_LABEL_KEYS = {
    "operation",
    "resource_type",
    "backend",
    "provider",
    "error_class",
    "quota",
    "slo",
}
_SAFE_LABEL_VALUE = re.compile(r"^[A-Za-z0-9_.:/-]{1,32}$")
_ALLOWED_LABEL_VALUES = {
    "operation": {"run", "command", "query", "projection", "scheduler", "outbox", "other"},
    "resource_type": {"attempt", "job", "lease", "project", "run", "other"},
    "backend": {"local", "object_store", "fake", "other"},
    "provider": {"github", "local", "fake", "other"},
    "error_class": {"timeout", "rate_limit", "auth", "conflict", "unavailable", "other"},
    "quota": {"runner", "storage", "provider", "project", "other"},
    "slo": {"latency", "availability", "recovery", "other"},
}


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _label_key(labels: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    safe: list[tuple[str, str]] = []
    for key, value in (labels or {}).items():
        key_text = str(key)
        if key_text not in _ALLOWED_LABEL_KEYS:
            continue
        value_text = str(redact(value))
        # Keep labels bounded and enum-like; never retain arbitrary payload text.
        if (
            not _SAFE_LABEL_VALUE.fullmatch(value_text)
            or value_text not in _ALLOWED_LABEL_VALUES.get(key_text, {"other"})
        ):
            value_text = "other"
        safe.append((key_text[:_MAX_LABEL_LENGTH], value_text))
    return tuple(sorted(safe))


@dataclass(frozen=True)
class MetricSnapshot:
    """A safe point-in-time view of counters and bounded observations."""

    counters: Mapping[str, int]
    observations: Mapping[str, Mapping[str, float | int]]
    generated_at: str

    def safe_dict(self) -> dict[str, Any]:
        return {
            "counters": dict(self.counters),
            "observations": {name: dict(values) for name, values in self.observations.items()},
            "generated_at": self.generated_at,
        }


class ObservabilityMetrics:
    """Thread-safe metrics collector with explicit cardinality and name gates."""

    def __init__(self, *, max_samples: int = _MAX_SAMPLES) -> None:
        if max_samples < 1:
            raise ValueError("max_samples must be positive")
        self._lock = RLock()
        self._max_samples = max_samples
        self._counters: Counter[tuple[str, tuple[tuple[str, str], ...]]] = Counter()
        self._samples: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = {}

    def increment(
        self,
        name: str,
        value: int = 1,
        *,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        if name not in _ALLOWED_NAMES:
            raise ValueError(f"unsupported metric: {name}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("metric increment must be a non-negative integer")
        with self._lock:
            self._counters[(name, _label_key(labels))] += value

    def observe(
        self,
        name: str,
        value: float,
        *,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        if name not in _ALLOWED_NAMES:
            raise ValueError(f"unsupported metric: {name}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError("metric observation must be a non-negative number")
        key = (name, _label_key(labels))
        with self._lock:
            values = self._samples.setdefault(key, [])
            values.append(float(value))
            if len(values) > self._max_samples:
                del values[: len(values) - self._max_samples]

    def record_latency(self, milliseconds: float, *, operation: str = "unknown") -> None:
        self.observe("latency_ms", milliseconds, labels={"operation": operation})

    def record_contention(self, *, resource_type: str = "unknown") -> None:
        self.increment("contention_total", labels={"resource_type": resource_type})

    def record_lease_expiry(self, *, resource_type: str = "unknown") -> None:
        self.increment("lease_expiry_total", labels={"resource_type": resource_type})

    def record_retry(self, *, operation: str = "unknown") -> None:
        self.increment("retry_total", labels={"operation": operation})

    def record_unknown(self, *, resource_type: str = "unknown") -> None:
        self.increment("unknown_total", labels={"resource_type": resource_type})

    def record_outbox(self, *, pending: int, lag_seconds: float | None = None) -> None:
        if pending < 0:
            raise ValueError("pending must be non-negative")
        self.increment("outbox_pending", pending)
        if lag_seconds is not None:
            self.observe("outbox_lag_seconds", lag_seconds)

    def record_artifact_missing(self, *, backend: str = "unknown") -> None:
        self.increment("artifact_missing_total", labels={"backend": backend})

    def record_provider_error(self, *, provider: str = "unknown", error_class: str = "unknown") -> None:
        self.increment(
            "provider_error_total",
            labels={"provider": provider, "error_class": error_class},
        )

    def record_quota_exhausted(self, *, quota: str = "unknown") -> None:
        self.increment("quota_exhausted_total", labels={"quota": quota})

    def record_slo_breach(self, *, slo: str = "unknown") -> None:
        self.increment("slo_breach_total", labels={"slo": slo})

    def snapshot(self) -> MetricSnapshot:
        with self._lock:
            counters: dict[str, int] = {}
            for (name, labels), value in self._counters.items():
                suffix = _format_labels(labels)
                counters[f"{name}{suffix}"] = value
            observations: dict[str, dict[str, float | int]] = {}
            for (name, labels), values in self._samples.items():
                if not values:
                    continue
                ordered = sorted(values)
                index = min(len(ordered) - 1, round(0.5 * (len(ordered) - 1)))
                suffix = _format_labels(labels)
                observations[f"{name}{suffix}"] = {
                    "count": len(values),
                    "min": min(values),
                    "max": max(values),
                    "p50": ordered[index],
                }
        return MetricSnapshot(counters, observations, _timestamp())


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    encoded = ",".join(f"{key}={value}" for key, value in labels)
    return "{" + encoded + "}"
