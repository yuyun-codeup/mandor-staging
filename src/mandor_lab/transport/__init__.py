"""Stable command/query transport primitives."""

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


def __getattr__(name: str):
    """Load LocalTransport lazily to keep application imports acyclic."""

    if name == "LocalTransport":
        from .local import LocalTransport

        return LocalTransport
    raise AttributeError(name)
