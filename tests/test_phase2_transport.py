from __future__ import annotations

from mandor_lab.application import ApplicationBoundary
from mandor_lab.config import ConfigRegistry
from mandor_lab.observability.read_model import OperatorReadModel
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport
from mandor_lab.workflows import WorkflowRegistry


def _transport() -> tuple[SQLiteStore, LocalTransport, ConfigRegistry, WorkflowRegistry]:
    store = SQLiteStore.open()
    configs = ConfigRegistry()
    workflows = WorkflowRegistry()
    app = ApplicationBoundary(
        store=store,
        config_registry=configs,
        workflow_registry=workflows,
        read_model=OperatorReadModel(store._connection),
    )
    return store, LocalTransport(app), configs, workflows


def test_command_query_boundary_keeps_correlation_and_project_scope() -> None:
    store, transport, _, _ = _transport()
    try:
        created = transport.handle(
            {
                "kind": "command",
                "name": "create_project",
                "correlation_id": "corr-create",
                "payload": {"project_id": "p1", "name": "Project"},
            }
        )
        assert created == {
            "correlation_id": "corr-create",
            "ok": True,
            "data": {"status": "accepted", "command": "create_project"},
        }
        transport.handle(
            {
                "kind": "command",
                "name": "create_task",
                "correlation_id": "corr-task",
                "payload": {"project_id": "p1", "task_id": "t1", "title": "Task"},
            }
        )
        transport.handle(
            {
                "kind": "command",
                "name": "create_run",
                "correlation_id": "corr-run",
                "payload": {"project_id": "p1", "run_id": "r1", "task_id": "t1"},
            }
        )
        runs = transport.handle(
            {
                "kind": "query",
                "name": "runs",
                "correlation_id": "corr-query",
                "payload": {"project_id": "p1"},
            }
        )
        assert runs["ok"] is True
        assert runs["correlation_id"] == "corr-query"
        assert runs["data"]["items"][0]["values"]["run_id"] == "r1"
        metrics = transport.handle(
            {
                "kind": "query",
                "name": "metrics",
                "correlation_id": "corr-metrics",
                "payload": {"project_id": "p1"},
            }
        )
        assert metrics["ok"] is True
        assert metrics["data"]["counts"]["dead_letters"] == 0
    finally:
        store.close()


def test_configuration_validation_activation_and_rollback() -> None:
    store, transport, configs, _ = _transport()
    try:
        transport.handle(
            {
                "kind": "command",
                "name": "create_config_revision",
                "correlation_id": "corr-config",
                "payload": {
                    "project_id": "p1",
                    "revision_id": "rev-1",
                    "version": 1,
                    "config": {"api_token": "do-not-return"},
                },
            }
        )
        transport.handle(
            {
                "kind": "command",
                "name": "create_config_revision",
                "correlation_id": "corr-config-2",
                "payload": {
                    "project_id": "p1",
                    "revision_id": "rev-2",
                    "version": 2,
                    "config": {"mode": "safe"},
                },
            }
        )
        first = transport.handle(
            {
                "kind": "command",
                "name": "activate_config",
                "correlation_id": "corr-activate",
                "payload": {"project_id": "p1", "revision_id": "rev-1"},
            }
        )
        assert first["ok"] is True
        assert "***REDACTED***" in str(first)
        transport.handle(
            {
                "kind": "command",
                "name": "activate_config",
                "correlation_id": "corr-activate-2",
                "payload": {"project_id": "p1", "revision_id": "rev-2"},
            }
        )
        rolled = configs.rollback("p1", "rev-1")
        assert rolled.state == "active"
        assert configs.active("p1").revision_id == "rev-1"
    finally:
        store.close()


def test_unknown_command_is_safe_error_and_workflow_registry_is_versioned() -> None:
    store, transport, _, workflows = _transport()
    try:
        response = transport.handle(
            {
                "kind": "command",
                "name": "drop_database",
                "correlation_id": "corr-bad",
                "payload": {},
            }
        )
        assert response["ok"] is False
        assert response["error"]["code"] == "invalid_request"
        accepted = transport.handle(
            {
                "kind": "command",
                "name": "register_workflow",
                "correlation_id": "corr-workflow",
                "payload": {
                    "workflow_id": "default",
                    "version": "1",
                    "steps": ["build", "test"],
                },
            }
        )
        assert accepted["ok"] is True
        assert workflows.resolve("default", "1").steps == ("build", "test")
    finally:
        store.close()
