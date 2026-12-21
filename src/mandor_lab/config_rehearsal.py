"""Owner-operated rehearsal for the SQLite-backed local configuration registry."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.application import ApplicationBoundary
from mandor_lab.observability import AuditLog
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

_PROJECT = "fixture-config-project"


def _call(transport: LocalTransport, kind: str, command: str, **payload) -> dict:
    return transport.handle({
        "kind": kind, "name": command, "correlation_id": "fixture-config",
        "payload": {"project_id": _PROJECT, **payload},
    })


def _require(condition: bool) -> None:
    if not condition:
        raise RuntimeError("durable config fixture invariant failed")


def rehearse() -> dict:
    with TemporaryDirectory(prefix="mandor-config-fixture-") as directory:
        path = Path(directory) / "fixture.sqlite"
        with SQLiteStore.open(path) as store:
            transport = LocalTransport(ApplicationBoundary(store=store))
            _require(_call(transport, "command", "create_project", name="Configuration fixture")["ok"])
            _require(_call(
                transport, "command", "create_task", task_id="fixture-task", title="Fixture",
            )["ok"])
            for version in (1, 2):
                _require(_call(
                    transport, "command", "create_config_revision", revision_id=f"revision-{version}",
                    version=version, config={"synthetic": {"mode": version}},
                )["ok"])
            _require(_call(
                transport, "command", "activate_config", revision_id="revision-1",
            )["ok"])
            _require(_call(
                transport, "command", "activate_config", revision_id="revision-2",
            )["ok"])
            _require(_call(
                transport, "command", "create_run", task_id="fixture-task", run_id="fixture-run",
            )["ok"])
        with SQLiteStore.open(path) as store:
            transport = LocalTransport(ApplicationBoundary(store=store))
            listed = _call(transport, "query", "config_revisions")
            _require([item["state"] for item in listed["data"]["items"]] == ["retired", "active"])
            for _ in range(2):
                _require(_call(
                    transport, "command", "rollback_config", revision_id="revision-1",
                )["ok"])
        with SQLiteStore.open(path) as store:
            transport = LocalTransport(ApplicationBoundary(store=store))
            listed = _call(transport, "query", "config_revisions")
            _require([item["state"] for item in listed["data"]["items"]] == ["active", "retired"])
            _require(store.fetch_one("runs", "fixture-run")["config_revision_id"] == "revision-2")
            with store.transaction() as con:
                actions = [entry.action for entry in AuditLog().list_for_project(con, _PROJECT)]
            _require(actions.count("config_revision.rollback") == 1)
    return {
        "schema_version": 1, "evidence": "synthetic-only", "revisions": 2,
        "active_persisted": True, "rollback_persisted": True, "same_target_retry_is_noop": True,
        "prior_run_pin_preserved": True,
    }


def main() -> int:
    if sys.argv[1:]:
        print('{"evidence": "synthetic-only", "error": "invalid_arguments"}')
        return 2
    try:
        report = rehearse()
    except Exception:  # noqa: BLE001 - no payload or raw runtime data on stdout
        print('{"evidence": "synthetic-only", "error": "fixture_rehearsal_failed"}')
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
