"""Deterministic local projection consumer with checkpoints and recovery.

The projection is a disposable read model.  It never mutates canonical state or
outbox records, and all materialized payloads are redacted before storage.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from mandor_lab.observability.metrics import ObservabilityMetrics
from mandor_lab.observability.redaction import redact
from mandor_lab.observability.traces import StructuredTraceLog

_ID = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{name} must be a bounded identifier")
    return value


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return "<opaque>"


@dataclass(frozen=True)
class ProjectionEvent:
    """The event fields required by a local projection."""

    event_id: str
    project_id: str
    event_type: str
    payload: Mapping[str, Any]
    sequence: int = 0
    correlation_id: str = "corr_projection"
    causation_id: str | None = None
    created_at: str = ""
    schema_version: int = 1

    def __post_init__(self) -> None:
        _id(self.event_id, "event_id")
        _id(self.project_id, "project_id")
        _id(self.event_type, "event_type")
        _id(self.correlation_id, "correlation_id")
        if self.causation_id:
            _id(self.causation_id, "causation_id")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        if self.schema_version != 1:
            raise ValueError("unsupported projection event schema version")
        if not isinstance(self.payload, Mapping):
            raise TypeError("event payload must be an object")

    @classmethod
    def from_value(cls, value: ProjectionEvent | Mapping[str, Any] | Any) -> ProjectionEvent:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            payload = value.get("payload", {})
            sequence = value.get("sequence", payload.get("sequence", 0) if isinstance(payload, Mapping) else 0)
            return cls(
                event_id=_id(value.get("event_id"), "event_id"),
                project_id=_id(value.get("project_id"), "project_id"),
                event_type=_id(value.get("event_type"), "event_type"),
                payload=dict(payload),
                sequence=int(sequence),
                correlation_id=_id(value.get("correlation_id", "corr_projection"), "correlation_id"),
                causation_id=(
                    _id(value["causation_id"], "causation_id")
                    if value.get("causation_id")
                    else None
                ),
                created_at=str(value.get("created_at", "")),
                schema_version=int(value.get("schema_version", 1)),
            )
        attributes = ("event_id", "project_id", "event_type", "payload")
        if all(hasattr(value, attr) for attr in attributes):
            payload = value.payload
            sequence = value.sequence if hasattr(value, "sequence") else payload.get("sequence", 0)
            created_at = value.created_at if hasattr(value, "created_at") else ""
            return cls(
                event_id=_id(value.event_id, "event_id"),
                project_id=_id(value.project_id, "project_id"),
                event_type=_id(value.event_type, "event_type"),
                payload=dict(payload),
                sequence=int(sequence),
                created_at=str(created_at),
            )
        raise TypeError("value is not a projection event")


@dataclass(frozen=True)
class ProjectionResult:
    status: str
    event_id: str
    project_id: str
    sequence: int
    pending_count: int = 0
    reason: str | None = None

    @property
    def applied(self) -> bool:
        return self.status in {"applied", "recovered"}


@dataclass(frozen=True)
class ProjectionDeadLetter:
    dead_letter_id: str
    event: ProjectionEvent
    reason: str
    attempts: int
    created_at: str

    def safe_dict(self) -> dict[str, Any]:
        return {
            "dead_letter_id": self.dead_letter_id,
            "event_id": self.event.event_id,
            "project_id": self.event.project_id,
            "event_type": self.event.event_type,
            "sequence": self.event.sequence,
            "reason": self.reason,
            "attempts": self.attempts,
            "created_at": self.created_at,
            "payload": _json_safe(redact(dict(self.event.payload))),
        }


@dataclass(frozen=True)
class ProjectionCheckpoint:
    project_id: str
    sequence: int
    pending_count: int
    dead_letter_count: int
    updated_at: str

    def safe_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "sequence": self.sequence,
            "pending_count": self.pending_count,
            "dead_letter_count": self.dead_letter_count,
            "updated_at": self.updated_at,
        }


class ProjectionConsumer:
    """Apply events exactly once per event ID and in sequence per project."""

    def __init__(
        self,
        consumer_id: str,
        *,
        metrics: ObservabilityMetrics | None = None,
        traces: StructuredTraceLog | None = None,
        max_pending: int = 1000,
    ) -> None:
        self.consumer_id = _id(consumer_id, "consumer_id")
        if max_pending < 1:
            raise ValueError("max_pending must be positive")
        self._lock = RLock()
        self._metrics = metrics
        self._traces = traces
        self._max_pending = max_pending
        self._checkpoints: dict[str, int] = {}
        self._processed: set[tuple[str, str]] = set()
        self._pending: dict[tuple[str, int], ProjectionEvent] = {}
        self._rows: dict[str, dict[str, dict[str, Any]]] = {}
        self._dead_letters: dict[str, ProjectionDeadLetter] = {}

    def consume(self, value: ProjectionEvent | Mapping[str, Any] | Any) -> ProjectionResult:
        event = ProjectionEvent.from_value(value)
        key = (event.project_id, event.event_id)
        with self._lock:
            checkpoint = self._checkpoints.get(event.project_id, 0)
            if key in self._processed or (event.sequence and event.sequence <= checkpoint):
                self._processed.add(key)
                return self._result(event, "replayed")

            if event.sequence and event.sequence > checkpoint + 1:
                if len(self._pending) >= self._max_pending:
                    return self._dead_letter(event, "projection pending buffer is full")
                self._pending[(event.project_id, event.sequence)] = event
                self._trace(event, "buffered", {"checkpoint": checkpoint})
                return self._result(event, "buffered", reason="out_of_order")

            return self._apply_and_drain(event)

    def rebuild(self, values: Iterable[ProjectionEvent | Mapping[str, Any] | Any]) -> None:
        """Clear the disposable projection and rebuild deterministically."""

        events = [ProjectionEvent.from_value(value) for value in values]
        events.sort(key=lambda item: (item.project_id, item.sequence, item.event_id))
        with self._lock:
            self._checkpoints.clear()
            self._processed.clear()
            self._pending.clear()
            self._rows.clear()
            self._dead_letters.clear()
            for event in events:
                self.consume(event)

    def recover_dead_letter(
        self,
        dead_letter_id: str,
        replacement: ProjectionEvent | Mapping[str, Any] | Any | None = None,
    ) -> ProjectionResult:
        with self._lock:
            dead_letter = self._dead_letters.get(dead_letter_id)
            if dead_letter is None:
                raise KeyError("projection dead letter was not found")
            event = ProjectionEvent.from_value(replacement or dead_letter.event)
            self._dead_letters.pop(dead_letter_id)
            self._processed.discard((event.project_id, event.event_id))
            result = self.consume(event)
            if result.status in {"dead_lettered", "buffered"}:
                return result
            self._trace(event, "recovered", {"dead_letter_id": dead_letter_id})
            return ProjectionResult(
                "recovered",
                result.event_id,
                result.project_id,
                result.sequence,
                result.pending_count,
            )

    def checkpoint(self, project_id: str) -> ProjectionCheckpoint:
        _id(project_id, "project_id")
        with self._lock:
            return ProjectionCheckpoint(
                project_id,
                self._checkpoints.get(project_id, 0),
                sum(1 for key in self._pending if key[0] == project_id),
                sum(1 for item in self._dead_letters.values() if item.event.project_id == project_id),
                _timestamp(),
            )

    def lag(self, project_id: str, *, head_sequence: int) -> int:
        if head_sequence < 0:
            raise ValueError("head_sequence must be non-negative")
        return max(0, head_sequence - self.checkpoint(project_id).sequence)

    def lag_visibility(self, head_sequences: Mapping[str, int]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for project_id, head_sequence in sorted(head_sequences.items()):
            checkpoint = self.checkpoint(project_id)
            result[project_id] = {
                "checkpoint": checkpoint.sequence,
                "head": head_sequence,
                "lag": self.lag(project_id, head_sequence=head_sequence),
                "pending": checkpoint.pending_count,
                "dead_letters": checkpoint.dead_letter_count,
            }
        return result

    def rows(self, project_id: str) -> dict[str, dict[str, Any]]:
        _id(project_id, "project_id")
        with self._lock:
            return _json_safe(redact(self._rows.get(project_id, {})))

    def dead_letters(self, project_id: str | None = None) -> tuple[dict[str, Any], ...]:
        with self._lock:
            values = self._dead_letters.values()
            if project_id:
                values = (item for item in values if item.event.project_id == project_id)
            return tuple(item.safe_dict() for item in values)

    def _apply_and_drain(self, event: ProjectionEvent) -> ProjectionResult:
        first = event
        current = event
        while True:
            try:
                self._apply(current)
            except (TypeError, ValueError) as error:
                result = self._dead_letter(current, str(error))
                if current is first:
                    return result
                return self._result(first, "applied", pending_count=result.pending_count)
            self._processed.add((current.project_id, current.event_id))
            if current.sequence:
                self._checkpoints[current.project_id] = current.sequence
            self._trace(current, "applied", {"checkpoint": self._checkpoints.get(current.project_id, 0)})
            next_sequence = self._checkpoints.get(current.project_id, 0) + 1
            pending_key = (current.project_id, next_sequence)
            pending = self._pending.pop(pending_key, None)
            if pending is None:
                return self._result(first, "applied")

            current = pending

    def _apply(self, event: ProjectionEvent) -> None:
        payload = dict(_json_safe(redact(dict(event.payload))))
        if payload.pop("__projection_error__", False):
            raise ValueError("projection event rejected by local projector")
        entity_id = payload.pop("entity_id", event.event_id)
        entity_id = _id(entity_id, "entity_id")
        project_rows = self._rows.setdefault(event.project_id, {})
        if event.event_type.endswith(".deleted") or payload.pop("deleted", False):
            project_rows.pop(entity_id, None)
            return
        project_rows[entity_id] = {
            **project_rows.get(entity_id, {}),
            **payload,
            "_event_id": event.event_id,
            "_event_type": event.event_type,
            "_sequence": event.sequence,
            "_correlation_id": event.correlation_id,
            "_causation_id": event.causation_id,
        }

    def _dead_letter(self, event: ProjectionEvent, reason: str) -> ProjectionResult:
        dead_letter_id = f"projection-{self.consumer_id}-{event.project_id}-{event.event_id}"
        existing = self._dead_letters.get(dead_letter_id)
        attempts = existing.attempts + 1 if existing else 1
        self._dead_letters[dead_letter_id] = ProjectionDeadLetter(
            dead_letter_id,
            event,
            redact(reason),
            attempts,
            existing.created_at if existing else _timestamp(),
        )
        self._processed.add((event.project_id, event.event_id))
        if self._metrics:
            self._metrics.record_retry(operation="projection")
        self._trace(event, "dead_lettered", {"reason": redact(reason), "attempts": attempts})
        return self._result(event, "dead_lettered", reason=redact(reason))

    def _result(
        self,
        event: ProjectionEvent,
        status: str,
        *,
        reason: str | None = None,
        pending_count: int | None = None,
    ) -> ProjectionResult:
        if pending_count is None:
            pending_count = sum(1 for key in self._pending if key[0] == event.project_id)
        return ProjectionResult(status, event.event_id, event.project_id, event.sequence, pending_count, reason)

    def _trace(self, event: ProjectionEvent, status: str, payload: Mapping[str, Any]) -> None:
        if self._traces:
            self._traces.emit(
                correlation_id=event.correlation_id,
                causation_id=event.causation_id,
                event_id=event.event_id,
                operation="projection",
                status=status,
                payload=payload,
            )
