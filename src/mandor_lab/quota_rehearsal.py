"""Owner-operated SQLite quota rehearsal using disposable synthetic data."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.application import ApplicationBoundary
from mandor_lab.project_access import Role
from mandor_lab.project_quota import DurableProjectQuota
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport


def _transport(store: SQLiteStore, project: str, role: Role) -> LocalTransport:
    return LocalTransport(ApplicationBoundary(
        store=store, project_quota_view=DurableProjectQuota(store, project, "fixture-actor", role)
    ))


def _invoke(transport, name, *, kind="command", **payload):
    return transport.handle({"kind": kind, "name": name, "payload": payload, "correlation_id": "fixture"})


def _ensure(condition: bool) -> None:
    if not condition:
        raise RuntimeError("quota fixture invariant failed")


def rehearse() -> dict[str, object]:
    with TemporaryDirectory(prefix="mandor-quota-") as directory:
        path = Path(directory) / "fixture.sqlite"
        with SQLiteStore.open(path) as store:
            for project, limit in (("fixture-a", 2), ("fixture-b", 5)):
                store.create_project(project, "Synthetic project")
                admin = _transport(store, project, Role.PROJECT_ADMIN)
                response = _invoke(
                    admin, "configure_project_quota", project_id=project, idempotency_key="fixture-policy",
                    policy={"max_concurrency": limit, "max_artifact_bytes": 32,
                            "max_retention_seconds": 10, "max_queue_depth": 3},
                )
                _ensure(response["ok"] and response["data"]["status"] == "configured")
            worker = _transport(store, "fixture-a", Role.WORKER)
            request = {"project_id": "fixture-a", "quota": "concurrency",
                       "amount": 2, "idempotency_key": "fixture-reserve"}
            _ensure(_invoke(worker, "reserve_project_quota", **request)["ok"])
        with SQLiteStore.open(path) as store:
            worker = _transport(store, "fixture-a", Role.WORKER)
            replay = _invoke(worker, "reserve_project_quota", **request)
            _ensure(replay["ok"] and replay["data"] == {"status": "reserved", "replayed": True})
            denied = _invoke(worker, "reserve_project_quota", **(request | {"idempotency_key": "fixture-limit"}))
            _ensure(not denied["ok"] and denied["error"]["details"]["reason_code"] == "quota_exceeded")
            cross = _invoke(worker, "reserve_project_quota", **(request | {"project_id": "fixture-b"}))
            _ensure(not cross["ok"] and cross["error"]["code"] == "forbidden")
            results = [
                _invoke(_transport(store, project, Role.AUDITOR), "project_quota_audit",
                        kind="query", project_id=project)
                for project in ("fixture-a", "fixture-b")
            ]
            remaining = [response["data"]["remaining"]["concurrency"] for response in results]
            _ensure(remaining == [0, 5])
    return {
        "schema_version": 1, "evidence": "synthetic-only", "policy_and_usage_survived_reopen": True,
        "replayed": True, "over_limit_denied": True, "cross_project_denied": True,
        "remaining_concurrency": remaining,
    }


def main() -> int:
    if sys.argv[1:]:
        print("This synthetic fixture takes no arguments.", file=sys.stderr)
        return 2
    try:
        report = rehearse()
    except Exception:  # noqa: BLE001 - only bounded evidence leaves the fixture
        print(json.dumps({"evidence": "synthetic-only", "error": "quota_fixture_failed"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
