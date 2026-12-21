"""Disposable project restore of a graph, quota balances, and idempotency receipts."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.observability import AuditLog
from mandor_lab.project_access import _QUOTA_LIMITS, Role
from mandor_lab.quota_rehearsal import _invoke, _transport
from mandor_lab.storage.backup import backup_database, verify_database
from mandor_lab.storage.project_restore import (
    _insert_fixture_graph,
    _select_fixture_graph,
    _validated,
    export_fixture_graph,
    fixture_graph_source,
)
from mandor_lab.storage.project_restore_plan import RestorePlanError
from mandor_lab.storage.sqlite import SQLiteStore

_SCHEMA = "mandor.fixture-project-accounting"
_PROVENANCE = "fixture.project_restore"
_CLOCK = datetime(2030, 1, 1, tzinfo=UTC)
_MAX_ROWS = 1_000
_MAX_INT = 2**63 - 1
_HASH = re.compile(r"[a-f0-9]{64}")
_LIMIT_FIELDS = tuple(_QUOTA_LIMITS.values())
_DECISIONS = frozenset({
    "configured", "reserved", "quota_exceeded", "policy_below_usage", "policy_unconfigured",
})
_POLICY = {
    "max_concurrency": 5,
    "max_artifact_bytes": 64,
    "max_retention_seconds": 60,
    "max_queue_depth": 4,
}


def _digest(bundle: dict) -> str:
    wire = json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return sha256(wire).hexdigest()


def _bounded_integer(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX_INT


def _valid_hash(value: object) -> bool:
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _scoped_row(row: object, fields: set[str], project: str) -> dict:
    if not isinstance(row, dict) or set(row) != fields | {"project_id"}:
        raise RestorePlanError("invalid_accounting_row")
    validated = dict(row)
    if validated["project_id"] != project:
        raise RestorePlanError("project_scope_denied")
    return validated


def _rows(value: object) -> list:
    if not isinstance(value, list) or len(value) > _MAX_ROWS:
        raise RestorePlanError("invalid_accounting_row_count")
    return value


def _validate_bundle(bundle: dict, project: str) -> dict:
    if not isinstance(bundle, dict) or set(bundle) != {
        "schema", "version", "graph", "policy", "usage", "receipts",
    }:
        raise RestorePlanError("invalid_accounting_manifest")
    if bundle["schema"] != _SCHEMA or type(bundle["version"]) is not int or bundle["version"] != 1:
        raise RestorePlanError("unsupported_accounting_manifest")
    graph = _validated(bundle["graph"], project)
    policy = _scoped_row(bundle["policy"], set(_LIMIT_FIELDS), project)
    if not all(_bounded_integer(policy[field]) for field in _LIMIT_FIELDS):
        raise RestorePlanError("invalid_quota_policy")

    usage = {}
    for raw in _rows(bundle["usage"]):
        row = _scoped_row(raw, {"quota", "used"}, project)
        quota, used = row["quota"], row["used"]
        if (
            not isinstance(quota, str) or quota not in _QUOTA_LIMITS or quota in usage
            or not _bounded_integer(used) or used > policy[_QUOTA_LIMITS[quota]]
        ):
            raise RestorePlanError("invalid_quota_usage")
        usage[quota] = row

    receipts = {}
    for raw in _rows(bundle["receipts"]):
        row = _scoped_row(raw, {"key_fingerprint", "request_fingerprint", "decision"}, project)
        key, request = row["key_fingerprint"], row["request_fingerprint"]
        decision = row["decision"]
        if not _valid_hash(key) or not _valid_hash(request):
            raise RestorePlanError("invalid_receipt_fingerprint")
        if key in receipts or not isinstance(decision, str) or decision not in _DECISIONS:
            raise RestorePlanError("invalid_quota_receipt")
        receipts[key] = row

    return {
        "schema": _SCHEMA,
        "version": 1,
        "graph": graph,
        "policy": policy,
        "usage": [usage[key] for key in sorted(usage)],
        "receipts": [receipts[key] for key in sorted(receipts)],
    }


def _capture(connection: sqlite3.Connection, project: str, *, preflight: bool) -> dict:
    graph = (
        export_fixture_graph(connection, bound_project=project, requested_project=project)
        if preflight else _select_fixture_graph(connection, project)
    )
    policy = connection.execute(
        """SELECT project_id, max_concurrency, max_artifact_bytes,
                  max_retention_seconds, max_queue_depth
           FROM project_quota_policies WHERE project_id = ?""",
        (project,),
    ).fetchone()
    usage = connection.execute(
        """SELECT project_id, quota, used FROM project_quota_usage
           WHERE project_id = ? ORDER BY quota LIMIT ?""",
        (project, _MAX_ROWS + 1),
    ).fetchall()
    receipts = connection.execute(
        """SELECT project_id, key_fingerprint, request_fingerprint, decision
           FROM project_quota_receipts
           WHERE project_id = ? ORDER BY key_fingerprint LIMIT ?""",
        (project, _MAX_ROWS + 1),
    ).fetchall()
    return _validate_bundle({
        "schema": _SCHEMA, "version": 1, "graph": graph,
        "policy": dict(policy) if policy is not None else None,
        "usage": [dict(row) for row in usage],
        "receipts": [dict(row) for row in receipts],
    }, project)


@dataclass(frozen=True, slots=True)
class _Destination:
    """The CLI never accepts a path; only the fixture harness supplies this owned one."""

    path: Path

    def open(self) -> SQLiteStore:
        return SQLiteStore.open(self.path)


@contextmanager
def _destination() -> Iterator[_Destination]:
    with TemporaryDirectory(prefix="mandor-accounting-restore-") as directory:
        yield _Destination(Path(directory) / "restored.sqlite")


def _apply(
    destination: _Destination, bundle: dict, *, project: str, expected_digest: str,
) -> None:
    # Preflight the complete bundle and check against a digest computed separately
    # from the origin's trusted fixture snapshot, not a digest embedded in the input.
    canonical = _validate_bundle(bundle, project)
    if not _valid_hash(expected_digest) or _digest(canonical) != expected_digest:
        raise RestorePlanError("accounting_snapshot_fingerprint_mismatch")
    try:
        with destination.open() as store, store.transaction(immediate=True) as con:
            _insert_fixture_graph(con, canonical["graph"], project)
            con.execute(
                """INSERT INTO project_quota_policies
                       (project_id, max_concurrency, max_artifact_bytes,
                        max_retention_seconds, max_queue_depth)
                   VALUES (:project_id, :max_concurrency, :max_artifact_bytes,
                           :max_retention_seconds, :max_queue_depth)""",
                canonical["policy"],
            )
            con.executemany(
                """INSERT INTO project_quota_usage (project_id, quota, used)
                   VALUES (:project_id, :quota, :used)""",
                canonical["usage"],
            )
            con.executemany(
                """INSERT INTO project_quota_receipts
                       (project_id, key_fingerprint, request_fingerprint, decision)
                   VALUES (:project_id, :key_fingerprint, :request_fingerprint, :decision)""",
                canonical["receipts"],
            )
            if _capture(con, project, preflight=False) != canonical:
                raise RestorePlanError("accounting_restore_roundtrip_mismatch")
            AuditLog().append(
                con, audit_id=f"fixture-project-restore:{project}", project_id=project,
                actor_id="fixture-restore-operator", action=_PROVENANCE, occurred_at=_CLOCK,
                payload={
                    "evidence": "synthetic-only", "source": "local-fixture-backup",
                    "snapshot_fingerprint": expected_digest,
                    "receipt_count": len(canonical["receipts"]),
                },
            )
    except sqlite3.Error:
        raise RestorePlanError("fixture_destination_conflict") from None


def _from_backup(path: Path, *, project: str) -> dict:
    # This path is generated inside the CLI's private work directory. Read the
    # physical copy without writes, and retain #100's in-memory-only preflight.
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as backup,
        closing(sqlite3.connect(":memory:")) as memory,
    ):
        backup.backup(memory)
        memory.row_factory = sqlite3.Row
        memory.execute("BEGIN")
        return _capture(memory, project, preflight=True)


def _ensure(condition: bool) -> None:
    if not condition:
        raise RestorePlanError("fixture_restore_verification_failed")


def _configure(store: SQLiteStore, project: str, *, limit: int = 5) -> None:
    response = _invoke(
        _transport(store, project, Role.PROJECT_ADMIN),
        "configure_project_quota",
        project_id=project,
        idempotency_key="fixture-policy",
        policy=_POLICY | {"max_concurrency": limit},
    )
    _ensure(response["ok"] is True)


def _seed_neighbor(store: SQLiteStore, project: str, *, limit: int) -> None:
    store.create_project(project, "Synthetic neighbor")
    store.create_task("fixture-task-2", project, "Synthetic neighbor task")
    store.create_run("fixture-run-2", project, "fixture-task-2")
    store.create_step("fixture-step-2", project, "fixture-run-2")
    _configure(store, project, limit=limit)


def _scope_record(connection: sqlite3.Connection, project: str) -> tuple:
    """Harness-only baseline comparison, never used by the restore implementation."""
    return (
        _capture(connection, project, preflight=False),
        AuditLog().list_for_project(connection, project),
    )


def rehearse() -> dict:
    neighbor = "fixture-project-2"
    with _destination() as destination, fixture_graph_source() as (source, project):
        _configure(source, project)
        _seed_neighbor(source, neighbor, limit=7)
        request = {
            "project_id": project, "quota": "concurrency", "amount": 2,
            "idempotency_key": "fixture-reserve",
        }
        reserved = _invoke(
            _transport(source, project, Role.WORKER), "reserve_project_quota", **request,
        )
        _ensure(reserved["ok"] and reserved["data"] == {"status": "reserved", "replayed": False})
        backup_path = destination.path.parent / "backup.sqlite"
        with source.transaction() as con:
            before = _scope_record(con, project)
            neighbor_before = _scope_record(con, neighbor)
        with source.transaction() as con:
            backup = backup_database(con, backup_path)
        _ensure(verify_database(backup_path).sha256 == backup.sha256)
        restored_input = _from_backup(backup_path, project=project)
        fingerprint = _digest(before[0])

        with destination.open() as store:
            _seed_neighbor(store, neighbor, limit=9)
            with store.transaction() as con:
                destination_neighbor = _scope_record(con, neighbor)
        _apply(destination, restored_input, project=project, expected_digest=fingerprint)

        with destination.open() as store:
            with store.transaction() as con:
                restored, audit = _scope_record(con, project)
                _ensure(restored == before[0])
                _ensure(_scope_record(con, neighbor) == destination_neighbor)
                _ensure(
                    len(audit) == 1 and audit[0].action == _PROVENANCE
                    and audit[0].payload["snapshot_fingerprint"] == fingerprint
                    and all(audit[0].audit_id != row.audit_id for row in before[1])
                )
            replay = _invoke(
                _transport(store, project, Role.WORKER), "reserve_project_quota", **request,
            )
            _ensure(replay["ok"] and replay["data"] == {"status": "reserved", "replayed": True})
            blocked = _invoke(
                _transport(store, project, Role.AUDITOR), "project_quota_audit",
                kind="query", project_id=neighbor,
            )
            _ensure(not blocked["ok"] and blocked["error"]["code"] == "forbidden")
            with store.transaction() as con:
                _ensure(_capture(con, project, preflight=False) == restored)
                _ensure(_scope_record(con, neighbor) == destination_neighbor)
        with source.transaction() as con:
            _ensure(_scope_record(con, project) == before)
            _ensure(_scope_record(con, neighbor) == neighbor_before)
    usage = sum(row["used"] for row in restored["usage"] if row["quota"] == "concurrency")
    return {
        "schema_version": 1,
        "evidence": "synthetic-only",
        "roundtrip_after_reopen": True,
        "graph": {name: len(restored["graph"][name]) for name in ("tasks", "runs", "steps")},
        "quota_receipts": len(restored["receipts"]),
        "remaining_concurrency": restored["policy"]["max_concurrency"] - usage,
        "reservation_replayed_without_new_usage": True,
        "source_unchanged": True,
        "neighbor_unchanged_and_access_denied": True,
        "new_provenance_events": len(audit),
        "historical_audit_and_authority_restored": False,
    }


def main() -> int:
    if sys.argv[1:]:
        print('{"evidence": "synthetic-only", "error": "invalid_arguments"}')
        return 2
    try:
        report = rehearse()
    except Exception:  # noqa: BLE001 - never disclose a path or raw fixture record
        print('{"evidence": "synthetic-only", "error": "fixture_restore_failed"}')
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
