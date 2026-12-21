"""Build project/role-scoped operator fixtures from a disposable read-only query surface."""

import json
from datetime import UTC, datetime

from mandor_lab.application import ApplicationBoundary
from mandor_lab.observability.audit import AuditLog
from mandor_lab.observability.dashboard import OperatorDashboardView
from mandor_lab.project_access import ProjectAccessController, Role
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

PROJECT = "preview-local"
NOW = "2026-01-15T10:10:00Z"
RESTRICTED_MARKER = "restricted-dashboard-fixture-marker"


def seed(store: SQLiteStore, *, incident: bool) -> None:
    store.create_project(PROJECT, "Mandor field rehearsal")
    store.create_project("preview-other", "Outside dashboard scope")
    store.create_task("task_outside", "preview-other", "Invisible to this project")
    store.create_task("task_release", PROJECT, "Verify release evidence", state="review")
    store.create_task("task_recovery", PROJECT, "Reconcile delayed runner", state="running")
    store.create_run("run_release", PROJECT, "task_release", workflow_id="release", state="succeeded")
    store.create_run("run_recovery", PROJECT, "task_recovery", workflow_id="recovery", state="running")
    store.create_step("step_review", PROJECT, "run_release", kind="review", role="reviewer", state="waiting_gate")
    store.create_step("step_run", PROJECT, "run_recovery", kind="execute", role="worker", state="running")
    store.create_attempt("att_review", PROJECT, "run_release", "step_review", state="succeeded")
    store.create_attempt("att_runner", PROJECT, "run_recovery", "step_run",
                         state="unknown" if incident else "running")
    store.create_job("job_waiting", PROJECT, kind="dispatch", state="pending")
    if incident:
        store.create_job("job_expired", PROJECT, kind="dispatch", state="retry")
        store.create_job("job_unknown", PROJECT, kind="dispatch", state="unknown")
    with store.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE runs SET created_at = ? WHERE project_id = ?", (NOW, PROJECT),
        )
        connection.execute(
            "INSERT INTO leases(lease_id,project_id,resource_type,resource_id,owner_id,fencing_token,"
            "expires_at,created_at) VALUES (?,?,?,?,?,?,?,?)",
            ("lease_runner", PROJECT, "attempt", "att_runner", RESTRICTED_MARKER, 7,
             "2026-01-15T10:09:00Z" if incident else "2026-01-15T10:15:00Z", NOW),
        )
        connection.execute(
            "UPDATE attempts SET lease_id = ?, fencing_token = ?, external_handle = ? "
            "WHERE attempt_id = ?",
            ("lease_runner", 7, RESTRICTED_MARKER, "att_runner"),
        )
        connection.execute(
            "INSERT INTO gates(gate_id,project_id,run_id,step_id,kind,required_role,state,"
            "required_artifacts_json) VALUES (?,?,?,?,?,?,?,?)",
            ("gate_release", PROJECT, "run_release", "step_review", "publish", "reviewer",
             "waiting", json.dumps(["artifact_restricted"])),
        )
        connection.execute(
            "INSERT INTO artifacts(artifact_id,project_id,digest,size_bytes,media_type,backend,uri,"
            "created_at) VALUES (?,?,?,?,?,?,?,?)",
            ("artifact_restricted", PROJECT, RESTRICTED_MARKER, 100, "text/plain", "local",
             "file:///" + RESTRICTED_MARKER, NOW),
        )
        connection.execute(
            "INSERT INTO reviews(review_id,project_id,run_id,step_id,reviewer_actor_id,decision,"
            "payload_json,created_at) VALUES (?,?,?,?,?,?,?,?)",
            ("review_checks", PROJECT, "run_release", "step_review", RESTRICTED_MARKER,
             "changes_requested", json.dumps({"secret": RESTRICTED_MARKER}), NOW),
        )
        connection.execute(
            "INSERT INTO publish_operations(publish_operation_id,project_id,task_id,reviewed_head,"
            "target_repository_role,target_ref,strategy,policy_revision,state,observed_target_head) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("publish_release", PROJECT, "task_release", "a" * 40, "primary",
             "refs/heads/" + RESTRICTED_MARKER, "propose", "1",
             "reconciling" if incident else "queued", "b" * 40),
        )
        if incident:
            for ref, kind, reason in (
                ("publish_release", "publish_operation", "target_drift"),
                ("att_runner", "attempt", "attempt_expired"),
            ):
                connection.execute(
                    "INSERT INTO recovery_records(recovery_id,project_id,resource_type,resource_id,"
                    "state,reason,payload_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    ("rec_" + ref, PROJECT, kind, ref, "pending", reason,
                     json.dumps({"secret": RESTRICTED_MARKER}), NOW, NOW),
                )
            connection.execute(
                "INSERT INTO dead_letters(dead_letter_id,project_id,job_id,reason,payload_json,"
                "created_at) VALUES (?,?,?,?,?,?)",
                ("dead_recovery", PROJECT, "job_expired", "retry_exhausted",
                 json.dumps({"secret": RESTRICTED_MARKER}), NOW),
            )
        for event_id, event_type, delivery, attempts in (
            ("evt_delivery", "review.requested", NOW, 1),
            ("evt_pending", "attempt.transition", None, 3 if incident else 0),
        ):
            connection.execute(
                "INSERT INTO outbox_events(event_id,project_id,event_type,payload_json,created_at,"
                "available_at,published_at,attempts) VALUES (?,?,?,?,?,?,?,?)",
                (event_id, PROJECT, event_type, json.dumps({"secret": RESTRICTED_MARKER}),
                 NOW, NOW, delivery, attempts),
            )
        events = [
            ("attempt.scheduled", {
                "run_id": "run_recovery", "attempt_id": "att_runner", "to_state": "pending",
                "correlation_id": "corr_recovery",
            }),
            ("attempt.transition", {
                "run_id": "run_recovery", "attempt_id": "att_runner", "from_state": "dispatching",
                "to_state": "unknown" if incident else "running",
                "correlation_id": "corr_recovery", "causation_id": "cause_dispatch",
            }),
            ("review.requested", {"run_id": "run_release", "correlation_id": "corr_release"}),
            ("review.recorded", {"run_id": "run_release", "correlation_id": "corr_release"}),
            ("operator.health.observed", {"status": "degraded" if incident else "ok"}),
            ("operator.slo.observed", {"p95_ms": 410 if incident else 84, "budget_ms": 250}),
            ("publish.emergency_brake.observed", {"status": "engaged" if incident else "disengaged"}),
        ]
        for index, (action, payload) in enumerate(events):
            AuditLog().append(
                connection, audit_id=f"audit_{index:02}", project_id=PROJECT, action=action,
                actor_id=RESTRICTED_MARKER, payload={**payload, "secret": RESTRICTED_MARKER},
                occurred_at=datetime(2026, 1, 15, 10, index, tzinfo=UTC),
            )
        AuditLog().append(
            connection, audit_id="audit_other", project_id="preview-other", action="other.project",
            actor_id="fixture", payload={}, occurred_at=datetime(2026, 1, 15, tzinfo=UTC),
        )


def transport(store: SQLiteStore, role: Role) -> LocalTransport:
    policy = ProjectAccessController()
    policy.register_project(PROJECT)
    policy.register_project("preview-other")
    projection = OperatorDashboardView(store._connection, policy, PROJECT, "preview-actor", role, NOW)
    return LocalTransport(ApplicationBoundary(store=store, operator_dashboard=projection))


def read(local: LocalTransport, **payload: str) -> dict:
    return local.handle({"kind": "query", "name": "operator_dashboard", "payload": payload})


def build_fixture() -> dict:
    views = {}
    for state in ("ready", "incident", "empty"):
        with SQLiteStore.open(":memory:") as store:
            if state == "empty":
                store.create_project(PROJECT, "Mandor field rehearsal")
            else:
                seed(store, incident=state == "incident")
            with store.transaction() as connection:
                connection.execute("PRAGMA query_only = ON")
            for role in (Role.PROJECT_ADMIN, Role.WORKER):
                result = read(transport(store, role), project_id=PROJECT)
                if not result["ok"]:
                    raise ValueError("Operator fixture query failed: " + result["error"]["code"])
                views[f"{state}:{role.value}"] = result["data"]
    return {"schema_version": 1, "views": views}


if __name__ == "__main__":
    print(json.dumps(build_fixture(), indent=2))
