"""Redacted structured correlation/causation records for local diagnostics."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from mandor_lab.observability.redaction import redact

_ID = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_OPERATIONS = {"projection", "command", "query", "scheduler", "outbox", "recovery", "health", "metrics", "other"}
_STATUSES = {
    "started", "accepted", "applied", "buffered", "replayed", "dead_lettered",
    "recovered", "failed", "completed", "other",
}


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _safe_id(value: str, name: str) -> str:
    if (
        not isinstance(value, str)
        or not _ID.fullmatch(value)
        or any(marker in value.casefold() for marker in ("token", "secret", "password", "credential"))
    ):
        raise ValueError(f"{name} must be a bounded correlation-safe identifier")
    return value


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return f"<{type(value).__name__}>"


def _category(value: str, allowed: set[str], name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty category")
    return value if value in allowed else "other"


@dataclass(frozen=True)
class TraceRecord:
    """A structured event record with no unredacted payload."""

    correlation_id: str
    causation_id: str | None
    event_id: str | None
    operation: str
    status: str
    occurred_at: str
    payload: Mapping[str, Any]

    def safe_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "causation_id": self.causation_id,
            "event_id": self.event_id,
            "operation": self.operation,
            "status": self.status,
            "occurred_at": self.occurred_at,
            "payload": _json_safe(redact(dict(self.payload))),
        }


class StructuredTraceLog:
    """Bounded in-process structured log for correlation and causation queries."""

    def __init__(self, *, max_records: int = 5000) -> None:
        if max_records < 1:
            raise ValueError("max_records must be positive")
        self._lock = RLock()
        self._max_records = max_records
        self._records: list[TraceRecord] = []

    def emit(
        self,
        *,
        correlation_id: str,
        operation: str,
        status: str,
        payload: Mapping[str, Any] | None = None,
        causation_id: str | None = None,
        event_id: str | None = None,
    ) -> TraceRecord:
        record = TraceRecord(
            _safe_id(correlation_id, "correlation_id"),
            _safe_id(causation_id, "causation_id") if causation_id else None,
            _safe_id(event_id, "event_id") if event_id else None,
            _category(operation, _OPERATIONS, "operation"),
            _category(status, _STATUSES, "status"),
            _timestamp(),
            _json_safe(redact(dict(payload or {}))),
        )
        with self._lock:
            self._records.append(record)
            if len(self._records) > self._max_records:
                del self._records[: len(self._records) - self._max_records]
        return record

    def for_correlation(self, correlation_id: str) -> tuple[TraceRecord, ...]:
        _safe_id(correlation_id, "correlation_id")
        with self._lock:
            return tuple(record for record in self._records if record.correlation_id == correlation_id)

    def for_causation(self, causation_id: str) -> tuple[TraceRecord, ...]:
        _safe_id(causation_id, "causation_id")
        with self._lock:
            return tuple(record for record in self._records if record.causation_id == causation_id)

    def records(self) -> tuple[TraceRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def json_lines(self) -> str:
        return "\n".join(
            json.dumps(record.safe_dict(), sort_keys=True, separators=(",", ":"))
            for record in self.records()
        )
