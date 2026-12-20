"""Transactional outbox and idempotent local consumer primitives."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability.redaction import redact


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class OutboxEvent:
    """An event that must be emitted in the same transaction as its mutation."""

    event_id: str
    project_id: str
    event_type: str
    payload: Mapping[str, Any]
    created_at: str = field(default_factory=_timestamp)
    available_at: str | None = None

    @property
    def effective_available_at(self) -> str:
        return self.available_at or self.created_at


@dataclass(frozen=True)
class DeliveryResult:
    """The observable result of one consumer delivery attempt."""

    status: str
    attempts: int
    error: str | None = None

    @property
    def delivered(self) -> bool:
        return self.status in {"delivered", "replayed"}


class TransactionalOutbox:
    """Append events using the caller's active SQLite transaction."""

    def emit(self, connection: Any, event: OutboxEvent) -> OutboxEvent:
        payload = redact(dict(event.payload))
        connection.execute(
            """
            INSERT INTO outbox_events(
                event_id, project_id, event_type, payload_json,
                created_at, available_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.project_id,
                event.event_type,
                json.dumps(payload, sort_keys=True, separators=(",", ":")),
                event.created_at,
                event.effective_available_at,
            ),
        )
        return OutboxEvent(
            event.event_id,
            event.project_id,
            event.event_type,
            payload,
            event.created_at,
            event.effective_available_at,
        )


class OutboxConsumer:
    """Deliver events once per consumer and dead-letter repeated failures."""

    def __init__(self, *, max_attempts: int = 3) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self._max_attempts = max_attempts

    def consume(
        self,
        connection: Any,
        *,
        event_id: str,
        consumer_id: str,
        handler: Callable[[Mapping[str, Any]], None],
    ) -> DeliveryResult:
        existing = connection.execute(
            """
            SELECT 1 FROM outbox_deliveries
            WHERE event_id = ? AND consumer_id = ?
            """,
            (event_id, consumer_id),
        ).fetchone()
        if existing is not None:
            return DeliveryResult("replayed", 0)

        row = connection.execute(
            """
            SELECT project_id, event_type, payload_json, attempts
            FROM outbox_events
            WHERE event_id = ?
            """,
            (event_id,),
        ).fetchone()
        if row is None:
            raise DomainError(
                ErrorCode.NOT_FOUND,
                "Outbox event was not found",
                details={"event_id": event_id},
            )

        with self._transaction(connection):
            existing = connection.execute(
                """
                SELECT 1 FROM outbox_deliveries
                WHERE event_id = ? AND consumer_id = ?
                """,
                (event_id, consumer_id),
            ).fetchone()
            if existing is not None:
                return DeliveryResult("replayed", 0)
            attempts = int(row["attempts"]) + 1
            connection.execute(
                "UPDATE outbox_events SET attempts = ? WHERE event_id = ?",
                (attempts, event_id),
            )

        payload = json.loads(row["payload_json"])
        try:
            handler(payload)
        except Exception as error:  # noqa: BLE001
            if attempts >= self._max_attempts:
                dead_letter_id = f"dead-{event_id}-{consumer_id}"
                with self._transaction(connection):
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO dead_letters(
                            dead_letter_id, project_id, reason, payload_json, created_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            dead_letter_id,
                            row["project_id"],
                            f"{type(error).__name__}: {error}",
                            json.dumps(redact(payload), sort_keys=True, separators=(",", ":")),
                            _timestamp(),
                        ),
                    )
                return DeliveryResult("dead_lettered", attempts, str(error))
            return DeliveryResult("retry_scheduled", attempts, str(error))

        with self._transaction(connection):
            inserted = connection.execute(
                """
                INSERT OR IGNORE INTO outbox_deliveries(
                    event_id, consumer_id, delivered_at, attempts
                ) VALUES (?, ?, ?, ?)
                """,
                (event_id, consumer_id, _timestamp(), attempts),
            )
            if inserted.rowcount != 1:
                return DeliveryResult("replayed", attempts)
            connection.execute(
                "UPDATE outbox_events SET published_at = ? WHERE event_id = ?",
                (_timestamp(), event_id),
            )
        return DeliveryResult("delivered", attempts)

    @contextmanager
    def _transaction(self, connection: Any) -> Iterator[Any]:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
