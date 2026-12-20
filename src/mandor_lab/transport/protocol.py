"""Stable transport envelopes for local and future HTTP/MCP adapters."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from mandor_lab.observability.redaction import redact


def _correlation_id(value: Any) -> str:
    if value is None or value == "":
        return f"corr_{uuid.uuid4().hex}"
    if not isinstance(value, str) or len(value) > 128 or not value.strip():
        raise ValueError("correlation_id must be a non-empty string of at most 128 characters")
    return value


@dataclass(frozen=True)
class CommandRequest:
    name: str
    payload: Mapping[str, Any]
    correlation_id: str
    actor_id: str = "system"
    idempotency_key: str | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> CommandRequest:
        if value.get("kind") not in (None, "command"):
            raise ValueError("request kind must be command")
        name = value.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("command name must be a non-empty string")
        payload = value.get("payload", {})
        if not isinstance(payload, Mapping):
            raise ValueError("command payload must be an object")
        actor_id = value.get("actor_id", "system")
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise ValueError("actor_id must be a non-empty string")
        idempotency_key = value.get("idempotency_key")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
        ):
            raise ValueError("idempotency_key must be a non-empty string")
        return cls(
            name.strip(),
            dict(payload),
            _correlation_id(value.get("correlation_id")),
            actor_id,
            idempotency_key,
        )


@dataclass(frozen=True)
class QueryRequest:
    name: str
    payload: Mapping[str, Any]
    correlation_id: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> QueryRequest:
        if value.get("kind") not in (None, "query"):
            raise ValueError("request kind must be query")
        name = value.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("query name must be a non-empty string")
        payload = value.get("payload", {})
        if not isinstance(payload, Mapping):
            raise ValueError("query payload must be an object")
        return cls(name.strip(), dict(payload), _correlation_id(value.get("correlation_id")))


@dataclass(frozen=True)
class ErrorEnvelope:
    code: str
    message: str
    retryable: bool = False
    details: Mapping[str, Any] | None = None

    def safe_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            result["details"] = redact(dict(self.details))
        return result


@dataclass(frozen=True)
class ResponseEnvelope:
    correlation_id: str
    ok: bool
    data: Any = None
    error: ErrorEnvelope | None = None

    def safe_dict(self) -> dict[str, Any]:
        response: dict[str, Any] = {"correlation_id": self.correlation_id, "ok": self.ok}
        if self.ok:
            response["data"] = redact(self.data)
        elif self.error is not None:
            response["error"] = self.error.safe_dict()
        return response


def parse_request(value: Mapping[str, Any]) -> CommandRequest | QueryRequest:
    kind = value.get("kind")
    if kind == "query":
        return QueryRequest.from_mapping(value)
    if kind in (None, "command"):
        return CommandRequest.from_mapping(value)
    raise ValueError("kind must be command or query")
