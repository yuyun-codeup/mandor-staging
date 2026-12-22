"""Build project/role-scoped operator fixtures from a disposable read-only query surface."""

import json

from mandor.application import ApplicationBoundary
from mandor.dashboard._sample_data import NOW, PROJECT, RESTRICTED_MARKER, seed
from mandor.observability.dashboard import OperatorDashboardView
from mandor.project_access import ProjectAccessController, Role
from mandor.storage.sqlite import SQLiteStore
from mandor.transport.local import LocalTransport

__all__ = ["RESTRICTED_MARKER", "build_fixture", "read", "seed", "transport"]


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
