"""Owner-operated rehearsal for the SQLite-backed local configuration registry."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType

from mandor_lab.application import ApplicationBoundary
from mandor_lab.config_sqlite import SQLiteConfigRegistry
from mandor_lab.observability import AuditLog
from mandor_lab.readiness import ReadinessInput, ReadinessReason, SecretReference
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

_PROJECT = "fixture-config-project"
_REFERENCE_FIELD = "fixture_reference"
_AVAILABLE = "fixture-reference-a"
_UNAVAILABLE = "fixture-reference-b"
_DUMMY_STATUS = MappingProxyType({_AVAILABLE: True, _UNAVAILABLE: False})
_DUMMY_LABEL = re.compile(r"fixture-reference-[a-z0-9][a-z0-9-]{0,31}")
_HOLD = {"release_decision": "HOLD", "publish_authorized": False}


def _call(transport: LocalTransport, kind: str, command: str, **payload) -> dict:
    return transport.handle({
        "kind": kind, "name": command, "correlation_id": "fixture-config",
        "payload": {"project_id": _PROJECT, **payload},
    })


def _require(condition: bool) -> None:
    if not condition:
        raise RuntimeError("durable config fixture invariant failed")


def _reference_evidence(
    registry: SQLiteConfigRegistry, requested_project: str,
) -> ReadinessInput | None:
    if requested_project != _PROJECT:
        return None  # No read of a different project's active revision.
    revision = registry.active(requested_project)
    label = revision.payload.get(_REFERENCE_FIELD) if revision is not None else None
    refs = ()
    if isinstance(label, str) and _DUMMY_LABEL.fullmatch(label):
        refs = (SecretReference(label, _DUMMY_STATUS.get(label, False)),)
    # Availability comes only from the persisted dummy label. Nothing else is
    # observed by this drill, so unrelated checks cannot imply overall readiness.
    return ReadinessInput(
        project_id=requested_project,
        schema_version=None,
        expected_schema_version=None,
        integrity_ok=None,
        config_valid=revision is not None,
        required_capabilities=("fixture-reference-check-only",),
        capabilities={},
        secret_refs=refs,
        queue_depth=None,
        queue_limit=None,
        outbox_age_seconds=None,
        outbox_age_limit_seconds=None,
        dead_letter_count=None,
        dead_letter_limit=None,
        recovery_count=None,
        recovery_limit=None,
        backup_valid=None,
        backup_age_seconds=None,
        backup_max_age_seconds=None,
        audit_available=None,
        emergency_brake_active=None,
    )


def _bound_transport(store: SQLiteStore) -> LocalTransport:
    registry = SQLiteConfigRegistry(store, bound_project_id=_PROJECT)
    return LocalTransport(ApplicationBoundary(
        store=store,
        config_registry=registry,
        readiness_evidence=lambda project: _reference_evidence(registry, project),
    ))


def _reference_check(transport: LocalTransport) -> dict:
    response = _call(transport, "query", "readiness")
    _require(response["ok"] is True)
    data = response["data"]
    _require(data["ready"] is False and data["publish_authorized"] is False)
    checks = [item for item in data["checks"] if item["name"] == "secret_references"]
    _require(len(checks) == 1)
    check = checks[0]
    _require(
        check["reason_code"] in (
            None,
            ReadinessReason.SECRET_REFERENCE_UNAVAILABLE.value,
            ReadinessReason.MISSING_SECRET_REFERENCE.value,
        )
    )
    return {"passed": check["passed"], "reason_code": check["reason_code"]}


def rehearse() -> dict:
    with TemporaryDirectory(prefix="mandor-config-fixture-") as directory:
        path = Path(directory) / "fixture.sqlite"
        with SQLiteStore.open(path) as store:
            transport = _bound_transport(store)
            _require(_call(transport, "command", "create_project", name="Configuration fixture")["ok"])
            _require(_call(
                transport, "command", "create_task", task_id="fixture-task", title="Fixture",
            )["ok"])
            _require(_call(
                transport, "command", "create_run", task_id="fixture-task", run_id="legacy-run",
            )["ok"])
            for version, label in enumerate((_AVAILABLE, _UNAVAILABLE), start=1):
                _require(_call(
                    transport, "command", "create_config_revision", revision_id=f"revision-{version}",
                    version=version, config={_REFERENCE_FIELD: label},
                )["ok"])
            _require(_call(
                transport, "command", "activate_config", revision_id="revision-1",
            )["ok"])
            initial = _reference_check(transport)
            _require(initial == {"passed": True, "reason_code": None})
            _require(_call(
                transport, "command", "activate_config", revision_id="revision-2",
            )["ok"])
            _require(_call(
                transport, "command", "create_run", task_id="fixture-task", run_id="fixture-run",
            )["ok"])
        with SQLiteStore.open(path) as store:
            transport = _bound_transport(store)
            listed = _call(transport, "query", "config_revisions")
            _require([item["state"] for item in listed["data"]["items"]] == ["retired", "active"])
            unavailable = _reference_check(transport)
            _require(unavailable == {
                "passed": False, "reason_code": ReadinessReason.SECRET_REFERENCE_UNAVAILABLE.value,
            })
            for _ in range(2):
                _require(_call(
                    transport, "command", "rollback_config", revision_id="revision-1",
                )["ok"])
        with SQLiteStore.open(path) as store:
            transport = _bound_transport(store)
            listed = _call(transport, "query", "config_revisions")
            _require([item["state"] for item in listed["data"]["items"]] == ["active", "retired"])
            restored = _reference_check(transport)
            _require(restored == {"passed": True, "reason_code": None})
            _require(store.fetch_one("runs", "fixture-run")["config_revision_id"] == "revision-2")
            _require(store.fetch_one("runs", "legacy-run")["config_revision_id"] == "default")
            with store.transaction() as con:
                audit = AuditLog().list_for_project(con, _PROJECT)
                side_effects = con.execute(
                    """SELECT EXISTS(SELECT 1 FROM attempts)
                              OR EXISTS(SELECT 1 FROM jobs)
                              OR EXISTS(SELECT 1 FROM outbox_events)
                              OR EXISTS(SELECT 1 FROM publish_operations)"""
                ).fetchone()[0]
            _require(side_effects == 0)
            rollback_records = sum(entry.action == "config_revision.rollback" for entry in audit)
            _require(rollback_records == 1)
            _require(all(
                set(entry.payload) <= {"revision_id", "version", "generation"} for entry in audit
            ))
    return {
        "schema_version": 1, "evidence": "synthetic-only", "revisions": 2,
        "active_persisted": True, "rollback_persisted": True, "same_target_retry_is_noop": True,
        "prior_run_pin_preserved": True, "legacy_run_pin_preserved": True,
        "rollback_audit_records": rollback_records,
        "reference_checks": {
            "initial": initial,
            "after_switch_reopen": unavailable,
            "after_rollback_reopen": restored,
        },
        **_HOLD,
    }


def main() -> int:
    if sys.argv[1:]:
        print(json.dumps({"evidence": "synthetic-only", "error": "invalid_arguments", **_HOLD}))
        return 2
    try:
        report = rehearse()
    except Exception:  # noqa: BLE001 - no payload or raw runtime data on stdout
        print(json.dumps({
            "evidence": "synthetic-only", "error": "fixture_rehearsal_failed", **_HOLD,
        }))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
