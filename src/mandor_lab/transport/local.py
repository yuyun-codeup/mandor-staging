"""Deterministic local transport used by tests and future MCP/HTTP adapters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mandor_lab.application import ApplicationBoundary
from mandor_lab.transport.protocol import ResponseEnvelope, parse_request


class LocalTransport:
    """Translate JSON-like requests to the application boundary only."""

    def __init__(self, application: ApplicationBoundary) -> None:
        self._application = application

    def handle(self, request: Mapping[str, Any]) -> dict[str, Any]:
        try:
            parsed = parse_request(request)
            response = self._application.handle(parsed)
        except (TypeError, ValueError) as error:
            correlation_id = str(request.get("correlation_id", "corr_invalid"))
            response = ResponseEnvelope(
                correlation_id,
                False,
                error={
                    "code": "invalid_request",
                    "message": str(error),
                    "retryable": False,
                },
            )
            # Keep malformed requests in the same safe envelope shape.
            return {
                "correlation_id": response.correlation_id,
                "ok": False,
                "error": response.error,
            }
        return response.safe_dict()
