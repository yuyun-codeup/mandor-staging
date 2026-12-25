"""Atomic, project-scoped queue admission and backpressure.

The admission helper is deliberately provider-neutral. It evaluates limits inside
the caller's SQLite write transaction and invokes the mutation only after the
capacity decision is accepted. Rejections therefore create no job, attempt,
outbox, or success audit row.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from mandor.domain.errors import DomainError, ErrorCode
from mandor.storage.sqlite import SQLiteStore


class CapacityReason(StrEnum):
    ACCEPTED = "accepted"
    QUEUE_CAPACITY_EXCEEDED = "queue_capacity_exceeded"
    QUEUE_IN_FLIGHT_EXCEEDED = "queue_in_flight_exceeded"


@dataclass(frozen=True, slots=True)
class QueueCapacityLimits:
    """Per-project queue limits. Zero is a valid intentional deny-all policy."""

    max_depth: int
    max_in_flight: int

    def __post_init__(self) -> None:
        if type(self.max_depth) is not int or self.max_depth < 0:
            raise ValueError("max_depth must be a non-negative integer")
        if type(self.max_in_flight) is not int or self.max_in_flight < 0:
            raise ValueError("max_in_flight must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    admitted: bool
    reason: CapacityReason
    project_id: str
    requested: int
    queue_depth: int
    in_flight: int

    def safe_dict(self) -> dict[str, object]:
        return {
            "admitted": self.admitted,
            "reason": self.reason.value,
            "project_id": self.project_id,
            "requested": self.requested,
            "queue_depth": self.queue_depth,
            "in_flight": self.in_flight,
        }


class QueueCapacityPolicy:
    """Pure capacity evaluation shared by the SQLite and fixture paths."""

    def __init__(self, limits: QueueCapacityLimits) -> None:
        self.limits = limits

    def evaluate(
        self,
        project_id: str,
        *,
        queue_depth: int,
        in_flight: int,
        requested: int = 1,
    ) -> AdmissionResult:
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id is required")
        for name, value in (
            ("queue_depth", queue_depth),
            ("in_flight", in_flight),
            ("requested", requested),
        ):
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if requested == 0:
            raise ValueError("requested must be positive")
        if queue_depth + requested > self.limits.max_depth:
            reason = CapacityReason.QUEUE_CAPACITY_EXCEEDED
        elif in_flight + requested > self.limits.max_in_flight:
            reason = CapacityReason.QUEUE_IN_FLIGHT_EXCEEDED
        else:
            reason = CapacityReason.ACCEPTED
        return AdmissionResult(
            admitted=reason is CapacityReason.ACCEPTED,
            reason=reason,
            project_id=project_id,
            requested=requested,
            queue_depth=queue_depth,
            in_flight=in_flight,
        )

    def admit(
        self,
        store: SQLiteStore,
        project_id: str,
        operation: Callable[[sqlite3.Connection], Any],
        *,
        requested: int = 1,
    ) -> tuple[AdmissionResult, Any | None]:
        """Evaluate and, only when accepted, run operation atomically.

        operation must use the supplied connection and must not open a
        second transaction. It is never called for a rejection.
        """

        if not callable(operation):
            raise TypeError("operation must be callable")
        with store.transaction(immediate=True) as connection:
            if connection.execute(
                "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone() is None:
                raise DomainError(ErrorCode.NOT_FOUND, "Queue project unavailable")
            queue_depth = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM jobs
                    WHERE project_id = ? AND state IN ('pending', 'retry', 'unknown')
                    """,
                    (project_id,),
                ).fetchone()[0]
            )
            in_flight = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM jobs
                    WHERE project_id = ? AND lease_id IS NOT NULL
                      AND state IN ('pending', 'retry', 'unknown', 'running')
                    """,
                    (project_id,),
                ).fetchone()[0]
            )
            result = self.evaluate(
                project_id,
                queue_depth=queue_depth,
                in_flight=in_flight,
                requested=requested,
            )
            if not result.admitted:
                return result, None
            return result, operation(connection)
