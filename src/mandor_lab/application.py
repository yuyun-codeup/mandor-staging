"""Policy-preserving application command/query boundary."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from mandor_lab.config import ConfigRegistry
from mandor_lab.config_sqlite import SQLiteConfigRegistry
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability.dashboard import OperatorDashboardView
from mandor_lab.observability.read_model import OperatorReadModel
from mandor_lab.project_access import AccessDeniedError, LocalProjectQuotaView
from mandor_lab.project_quota import DurableProjectQuota
from mandor_lab.readiness import (
    CheckResult,
    ReadinessEvaluator,
    ReadinessInput,
    ReadinessReason,
)
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.protocol import (
    CommandRequest,
    ErrorEnvelope,
    QueryRequest,
    ResponseEnvelope,
)


def _required(payload: Mapping[str, Any], key: str) -> Any:
    value = payload.get(key)
    if value is None or value == "":
        raise ValueError(f"{key} is required")
    return value


class ApplicationBoundary:
    """The only mutation/query surface exposed to a transport.

    Commands are an explicit allow-list.  There is intentionally no generic
    SQL or arbitrary adapter invocation, so a transport cannot bypass domain
    policy by forwarding an unknown operation.
    """

    def __init__(
        self,
        *,
        store: Any,
        config_registry: ConfigRegistry | None = None,
        workflow_registry: Any | None = None,
        read_model: OperatorReadModel | None = None,
        readiness_evidence: Callable[[str], ReadinessInput | None]
        | Mapping[str, ReadinessInput]
        | None = None,
        liveness_probe: Callable[[], bool] | None = None,
        project_quota_view: LocalProjectQuotaView | DurableProjectQuota | None = None,
        operator_dashboard: OperatorDashboardView | None = None,
    ) -> None:
        self.store = store
        if isinstance(config_registry, SQLiteConfigRegistry) and config_registry.store is not store:
            raise ValueError("SQLite config registry must use the application's SQLite store")
        if config_registry is None:
            config_registry = (
                SQLiteConfigRegistry(store) if isinstance(store, SQLiteStore) else ConfigRegistry()
            )
        self.config_registry = config_registry
        self.workflow_registry = workflow_registry
        self.read_model = read_model or OperatorReadModel(store._connection)
        self.readiness_evidence = readiness_evidence
        self.liveness_probe = liveness_probe
        if isinstance(project_quota_view, DurableProjectQuota) and project_quota_view.store is not store:
            raise ValueError("Durable project quota must use the application's SQLite store")
        self.project_quota_view = project_quota_view
        self.operator_dashboard = operator_dashboard
        self.readiness_evaluator = ReadinessEvaluator()

    def handle(self, request: CommandRequest | QueryRequest) -> ResponseEnvelope:
        try:
            data = (
                self.dispatch_command(request)
                if isinstance(request, CommandRequest)
                else self.execute_query(request)
            )
            return ResponseEnvelope(request.correlation_id, True, data=data)
        except DomainError as error:
            return ResponseEnvelope(
                request.correlation_id,
                False,
                error=ErrorEnvelope(
                    str(getattr(error.code, "value", error.code)),
                    error.message,
                    error.retryable,
                    error.details,
                ),
            )
        except (KeyError, TypeError, ValueError) as error:
            return ResponseEnvelope(
                request.correlation_id,
                False,
                error=ErrorEnvelope("invalid_request", str(error)),
            )
        except sqlite3.IntegrityError:
            return ResponseEnvelope(
                request.correlation_id,
                False,
                error=ErrorEnvelope("conflict", "The requested resource conflicts with canonical state"),
            )
        except sqlite3.Error:
            return ResponseEnvelope(
                request.correlation_id,
                False,
                error=ErrorEnvelope("storage_error", "The storage operation failed", retryable=True),
            )
        except Exception:  # noqa: BLE001
            return ResponseEnvelope(
                request.correlation_id,
                False,
                error=ErrorEnvelope("internal_error", "The application could not complete the request"),
            )


    def _read_liveness(self) -> dict[str, object]:
        if self.liveness_probe is None:
            return {
                "alive": False,
                "reason_code": "liveness_source_unavailable",
                "message": "liveness evidence source is not configured",
            }
        try:
            alive = self.liveness_probe()
        except Exception as error:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Liveness evidence is malformed",
            ) from error
        if not isinstance(alive, bool):
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Liveness evidence is malformed",
            )
        return self.readiness_evaluator.liveness(process_alive=alive).safe_dict()

    def _read_readiness(self, project_id: str) -> dict[str, object]:
        evidence_source = self.readiness_evidence
        if evidence_source is None:
            return self._missing_readiness(project_id)
        try:
            evidence = (
                evidence_source(project_id)
                if callable(evidence_source)
                else evidence_source.get(project_id)
            )
        except Exception as error:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Readiness evidence is malformed",
                details={"project_id": project_id},
            ) from error
        if evidence is None:
            return self._missing_readiness(project_id)
        if not isinstance(evidence, ReadinessInput):
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Readiness evidence is malformed",
                details={"project_id": project_id},
            )
        try:
            report = self.readiness_evaluator.evaluate(
                evidence,
                requested_project_id=project_id,
            )
        except (TypeError, ValueError) as error:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Readiness evidence is malformed",
                details={"project_id": project_id},
            ) from error
        return report.safe_dict()

    @staticmethod
    def _missing_readiness(project_id: str) -> dict[str, object]:
        return {
            "project_id": project_id,
            "ready": False,
            "checks": [
                CheckResult(
                    "evidence_source",
                    False,
                    ReadinessReason.EVIDENCE_UNAVAILABLE,
                    "readiness evidence source is not configured",
                ).safe_dict()
            ],
            "publish_authorized": False,
        }

    def dispatch_command(self, request: CommandRequest) -> dict[str, Any]:
        payload = request.payload
        name = request.name
        if name in {"configure_project_quota", "reserve_project_quota"}:
            if not isinstance(self.project_quota_view, DurableProjectQuota):
                raise DomainError(ErrorCode.FORBIDDEN, "Project quota command unavailable")
            return self.project_quota_view.command(name, payload)
        if name == "create_project":
            self.store.create_project(str(_required(payload, "project_id")), str(_required(payload, "name")))
            return {"status": "accepted", "command": name}
        if name == "create_task":
            self.store.create_task(
                str(_required(payload, "task_id")),
                str(_required(payload, "project_id")),
                str(_required(payload, "title")),
                state=str(payload.get("state", "ready")),
            )
            return {"status": "accepted", "command": name}
        if name == "create_run":
            project_id = str(_required(payload, "project_id"))
            config_revision_id = str(payload.get("config_revision_id", "default"))
            if isinstance(self.config_registry, SQLiteConfigRegistry):
                active = self.config_registry.active(project_id)
                if active is not None and "config_revision_id" not in payload:
                    config_revision_id = active.revision_id
                elif config_revision_id != (active.revision_id if active is not None else "default"):
                    raise DomainError(ErrorCode.CONFIG_CONFLICT, "Run configuration is not active")
            self.store.create_run(
                str(_required(payload, "run_id")),
                project_id,
                str(_required(payload, "task_id")),
                workflow_id=str(payload.get("workflow_id", "default")),
                workflow_version=str(payload.get("workflow_version", "1")),
                engine_id=str(payload.get("engine_id", "builtin")),
                engine_version=str(payload.get("engine_version", "1")),
                config_revision_id=config_revision_id,
                state=str(payload.get("state", "pending")),
            )
            return {"status": "accepted", "command": name}
        if name == "create_job":
            self.store.create_job(
                str(_required(payload, "job_id")),
                str(_required(payload, "project_id")),
                kind=str(payload.get("kind", "test")),
                state=str(payload.get("state", "pending")),
            )
            return {"status": "accepted", "command": name}
        if name == "create_config_revision":
            version = _required(payload, "version")
            if not isinstance(self.config_registry, SQLiteConfigRegistry):
                version = int(version)  # Preserve the injected in-memory fixture contract.
            revision = self.config_registry.create_revision(
                project_id=str(_required(payload, "project_id")),
                revision_id=str(_required(payload, "revision_id")),
                version=version,
                payload=payload.get("config", {}),
            )
            return {"status": "accepted", "revision": revision.safe_dict()}
        if name == "activate_config":
            revision = self.config_registry.activate(
                str(_required(payload, "project_id")), str(_required(payload, "revision_id"))
            )
            return {"status": "accepted", "revision": revision.safe_dict()}
        if name == "rollback_config":
            revision = self.config_registry.rollback(
                str(_required(payload, "project_id")), str(_required(payload, "revision_id"))
            )
            return {"status": "accepted", "revision": revision.safe_dict()}
        if name == "register_workflow":
            if self.workflow_registry is None:
                raise ValueError("workflow registry is not configured")
            from mandor_lab.workflows import WorkflowDefinition

            definition = WorkflowDefinition(
                workflow_id=str(_required(payload, "workflow_id")),
                version=str(_required(payload, "version")),
                steps=tuple(str(step) for step in payload.get("steps", ())),
                metadata=payload.get("metadata", {}),
            )
            self.workflow_registry.register(definition)
            return {"status": "accepted", "workflow": definition.safe_dict()}
        raise ValueError(f"unsupported command: {name}")

    def execute_query(self, request: QueryRequest) -> Any:
        payload = request.payload
        name = request.name
        if name == "health":
            project_id = payload.get("project_id")
            return self.read_model.health(str(project_id) if project_id else None).safe_dict()
        if name == "liveness":
            return self._read_liveness()
        if name == "readiness":
            project_id = _required(payload, "project_id")
            if not isinstance(project_id, str) or not project_id.strip():
                raise ValueError("project_id must be a non-empty string")
            return self._read_readiness(project_id)
        if name == "project_quota_audit":
            if self.project_quota_view is None:
                raise DomainError(ErrorCode.FORBIDDEN, "Quota audit unavailable")
            project = _required(payload, "project_id")
            if not isinstance(project, str) or not project.strip():
                raise ValueError("project_id must be a non-empty string")
            project = project.strip()
            try:
                remaining = self.project_quota_view.remaining(project)
            except AccessDeniedError as error:
                raise DomainError(ErrorCode.FORBIDDEN, "Quota audit unavailable") from error
            return {"project_id": project, "remaining": remaining}
        if name == "metrics":
            return self.read_model.metrics(str(_required(payload, "project_id"))).safe_dict()
        if name == "operator_dashboard":
            if self.operator_dashboard is None:
                raise DomainError(ErrorCode.FORBIDDEN, "Operator dashboard unavailable")
            return self.operator_dashboard.read(payload.get("project_id"))
        if name == "audit_page":
            return self.read_model.audit_page(
                _required(payload, "project_id"),
                action=payload.get("action", ""),
                page=payload.get("page", 0),
                size=payload.get("size", 20),
            )
        query_map = {
            "runs": self.read_model.list_runs,
            "jobs": self.read_model.list_jobs,
            "outbox": self.read_model.list_outbox,
            "dead_letters": self.read_model.list_dead_letters,
            "audit": self.read_model.list_audit,
            "recovery": self.read_model.list_recovery,
        }
        if name in query_map:
            project_id = str(_required(payload, "project_id"))
            rows = query_map[name](project_id, limit=int(payload.get("limit", 100)))
            return {"items": [row.safe_dict() for row in rows]}
        if name == "config_revisions":
            project_id = str(_required(payload, "project_id"))
            return {
                "items": [revision.safe_dict() for revision in self.config_registry.list_revisions(project_id)]
            }
        if name == "workflows":
            if self.workflow_registry is None:
                raise ValueError("workflow registry is not configured")
            return {"items": [definition.safe_dict() for definition in self.workflow_registry.list()]}
        raise ValueError(f"unsupported query: {name}")
