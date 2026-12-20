"""Stable command/query transport primitives."""

from .local import LocalTransport
from .protocol import (
    CommandRequest,
    ErrorEnvelope,
    QueryRequest,
    ResponseEnvelope,
    parse_request,
)

__all__ = [
    "CommandRequest",
    "ErrorEnvelope",
    "LocalTransport",
    "QueryRequest",
    "ResponseEnvelope",
    "parse_request",
]
