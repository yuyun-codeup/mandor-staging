"""Focused regression tests for readiness project scope validation."""

from __future__ import annotations

import pytest

from mandor_lab.application import ApplicationBoundary
from mandor_lab.storage import SQLiteStore
from mandor_lab.transport.local import LocalTransport


def _transport() -> tuple[SQLiteStore, LocalTransport]:
    store = SQLiteStore.open()
    return store, LocalTransport(ApplicationBoundary(store=store))


@pytest.mark.parametrize("payload", [{}, {"project_id": ""}, {"project_id": " "}, {"project_id": 7}])
def test_readiness_rejects_missing_empty_whitespace_and_non_string_scope(payload) -> None:
    store, transport = _transport()
    try:
        response = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-scope-regression",
                "payload": payload,
            }
        )
        assert response["ok"] is False
        assert response["correlation_id"] == "corr-scope-regression"
        assert response["error"]["code"] == "invalid_request"
        assert "project_id" not in str(response["error"].get("details", {}))
    finally:
        store.close()


def test_health_query_remains_compatible() -> None:
    store, transport = _transport()
    try:
        response = transport.handle(
            {
                "kind": "query",
                "name": "health",
                "correlation_id": "corr-health",
                "payload": {},
            }
        )
        assert response["ok"] is True
        assert response["correlation_id"] == "corr-health"
    finally:
        store.close()
