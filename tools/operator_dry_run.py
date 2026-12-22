"""Run only disposable operator checks and emit one public fixture manifest."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlite_benchmark_evidence import classify_file

from mandor_lab.application import ApplicationBoundary
from mandor_lab.config import ConfigRegistry, ConfigValidationError
from mandor_lab.domain.errors import DomainError
from mandor_lab.readiness import ReadinessInput, SecretReference
from mandor_lab.release_evidence import evaluate as evaluate_release_fixture
from mandor_lab.storage.backup import backup_database, restore_database, verify_database
from mandor_lab.storage.project_restore import (
    export_fixture_graph,
    fixture_graph_source,
    restore_fixture_graph,
)
from mandor_lab.storage.project_restore_plan import RestorePlanError
from mandor_lab.storage.snapshot_artifact_restore import rehearse as rehearse_linked_restore
from mandor_lab.storage.sqlite import MIGRATIONS
from mandor_lab.transport.local import LocalTransport

_ROOT = Path(__file__).resolve().parent.parent
_LIMITS = {
    "config": "One in-memory configuration revision; no environment configuration.",
    "health": "Local database and query; no service or provider probe.",
    "readiness": "Injected fixture counters, capabilities and reference availability.",
    "sqlite_backup_restore": "One disposable SQLite backup and copy; no existing database.",
    "project_graph_restore": "Task/run/step only; no artifacts or operational restore.",
    "linked_snapshot_restore": "One sealed local SQLite snapshot and required artifact bytes only.",
    "release_fixture": "Sample package consistency; no verification of the real CI run.",
    "sqlite_fixture_windows": "Parse and classify existing examples; no benchmark or staging data.",
}


def _check(name: str, passed: bool, *, reason: str | None = None, **details: object) -> dict:
    return {
        "status": "pass" if passed else "fail",
        "limit": _LIMITS[name],
        "reason": reason,
        **details,
    }


def _backup_and_restore(source) -> tuple[dict, int | None]:
    try:
        with TemporaryDirectory(prefix="mandor-fixture-") as directory:
            backup_path = Path(directory) / "backup.db"
            restore_path = Path(directory) / "restored.db"
            with source.transaction() as connection:
                backup = backup_database(connection, backup_path)
            restore = restore_database(backup_path, restore_path)
            backup_check = verify_database(backup_path)
            restore_check = verify_database(restore_path)
            counts = dict(restore.table_counts)
            passed = (
                backup.sha256 == backup_check.sha256
                and restore.sha256 == restore_check.sha256
                and backup.schema_version == restore.schema_version
                and backup.integrity_check == restore.integrity_check == "ok"
                and backup.table_counts == restore.table_counts
                and all(counts.get(table) == 1 for table in ("tasks", "runs", "steps"))
            )
            return (
                _check(
                    "sqlite_backup_restore",
                    passed,
                    reason=None if passed else "backup_restore_mismatch",
                ),
                restore.schema_version,
            )
    except (OSError, sqlite3.Error, DomainError):
        # Never reflect a SQLite exception, path or other diagnostic in public output.
        return _check("sqlite_backup_restore", False, reason="backup_restore_unavailable"), None


def _graph_restore(source, project: str) -> dict:
    scope = {"bound_project": project, "requested_project": project}
    try:
        with source.transaction() as connection:
            expected = export_fixture_graph(connection, **scope)
        with (
            restore_fixture_graph(expected, bound_project=project) as restored,
            restored.transaction() as connection,
        ):
            observed = export_fixture_graph(connection, **scope)
        with source.transaction() as connection:
            source_after = export_fixture_graph(connection, **scope)
        passed = expected == observed == source_after and all(
            len(observed[table]) == 1 for table in ("tasks", "runs", "steps")
        )
        return _check(
            "project_graph_restore",
            passed,
            reason=None if passed else "project_graph_mismatch",
        )
    except (RestorePlanError, sqlite3.Error):
        return _check("project_graph_restore", False, reason="project_graph_unavailable")


def _query_checks(source, project: str, backup_check: dict, schema: int | None) -> dict:
    config = ConfigRegistry()
    try:
        revision = config.create_revision(
            project_id=project,
            revision_id="fixture-v1",
            version=1,
            payload={"fixture": True},
        )
        config.activate(project, revision.revision_id)
        active = config.active(project)
        config_ok = active is not None and active.revision_id == revision.revision_id
    except ConfigValidationError:
        config_ok = False

    def alive() -> bool:
        with source.transaction() as connection:
            return connection.execute("SELECT 1").fetchone()[0] == 1

    evidence = ReadinessInput(
        project_id=project,
        schema_version=schema,
        expected_schema_version=MIGRATIONS[-1][0],
        integrity_ok=backup_check["status"] == "pass",
        config_valid=config_ok,
        required_capabilities=("fixture",),
        capabilities={"fixture": True},
        secret_refs=(SecretReference("fixture-ref", True),),
        queue_depth=0,
        queue_limit=10,
        outbox_age_seconds=0,
        outbox_age_limit_seconds=60,
        dead_letter_count=0,
        dead_letter_limit=0,
        recovery_count=0,
        recovery_limit=0,
        backup_valid=backup_check["status"] == "pass",
        backup_age_seconds=0,
        backup_max_age_seconds=3600,
        audit_available=True,
        emergency_brake_active=False,
    )
    transport = LocalTransport(
        ApplicationBoundary(
            store=source,
            config_registry=config,
            liveness_probe=alive,
            readiness_evidence={project: evidence},
        )
    )

    def query(name: str) -> dict:
        response = transport.handle(
            {
                "kind": "query",
                "name": name,
                "correlation_id": f"fixture-{name}",
                "payload": {} if name == "liveness" else {"project_id": project},
            }
        )
        return response["data"] if response.get("ok") is True else {}

    health = query("health")
    live = query("liveness").get("alive") is True
    healthy = health.get("status") == "ok" and health.get("counts", {}).get("runs") == 1
    readiness = query("readiness")
    ready = readiness.get("ready") is True and readiness.get("publish_authorized") is False
    return {
        "config": _check("config", config_ok, reason=None if config_ok else "fixture_config_invalid"),
        "health": _check(
            "health", healthy and live, reason=None if (healthy and live) else "fixture_unhealthy"
        ),
        "readiness": _check("readiness", ready, reason=None if ready else "fixture_not_ready"),
    }


def _fixture_evidence(release_path: Path, windows_path: Path) -> dict:
    try:
        with release_path.open("rb") as stream:
            release = evaluate_release_fixture(stream)
        valid = release["fixture_valid"] is True
        release_check = _check("release_fixture", valid, reason=release["reason"])
    except FileNotFoundError:
        release_check = _check("release_fixture", False, reason="fixture_missing")
    except OSError:
        release_check = _check("release_fixture", False, reason="fixture_unreadable")
    try:
        windows = classify_file(windows_path)
        complete = windows["history"] == "consecutive"
        window_check = _check(
            "sqlite_fixture_windows",
            complete,
            reason=None if complete else "fixture_history_incomplete",
            history=windows["history"],
            signals=windows["signals"],
        )
    except FileNotFoundError:
        window_check = _check("sqlite_fixture_windows", False, reason="fixture_missing")
    except (OSError, ValueError, TypeError, RecursionError):
        window_check = _check("sqlite_fixture_windows", False, reason="invalid_fixture")
    return {"release_fixture": release_check, "sqlite_fixture_windows": window_check}


def run_checks() -> dict:
    """Use only repository fixtures; no caller-supplied paths or provider configuration."""
    checks = _fixture_evidence(
        _ROOT / "docs/operations/release-fixture/sample.json",
        _ROOT / "tools/fixtures/sqlite-windows.v1.json",
    )
    try:
        with fixture_graph_source() as (source, project):
            backup_check, schema = _backup_and_restore(source)
            checks["sqlite_backup_restore"] = backup_check
            checks["project_graph_restore"] = _graph_restore(source, project)
            checks.update(_query_checks(source, project, backup_check, schema))
    except (OSError, sqlite3.Error, DomainError, ValueError, TypeError):
        for name in _LIMITS.keys() - {
            "release_fixture", "sqlite_fixture_windows", "linked_snapshot_restore",
        }:
            checks[name] = _check(name, False, reason="fixture_preflight_unavailable")
    linked = rehearse_linked_restore()
    checks["linked_snapshot_restore"] = _check(
        "linked_snapshot_restore", linked["status"] == "pass", reason=linked["reason"],
        counts=linked.get("counts"), decision=linked["decision"],
    )
    return checks


class _SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "invalid dry-run arguments\n")


def main() -> int:
    parser = _SafeParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--source", choices=("local", "github-actions"), default="local")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit_sha):
        parser.error("invalid commit SHA")
    if not all(re.fullmatch(r"[1-9][0-9]{0,19}", v) for v in (args.run_id, args.run_attempt)):
        parser.error("invalid run metadata")

    checks = run_checks()
    passed = all(check["status"] == "pass" for check in checks.values())
    report = {
        "schema_version": 1,
        "evidence_class": "automated-local",
        "scope": "synthetic-fixture-only",
        "provenance": {
            "commit_sha": args.commit_sha,
            "run_id": args.run_id,
            "run_attempt": args.run_attempt,
            "source": args.source,
        },
        "fixture_status": "pass" if passed else "fail",
        "checks": checks,
        "staging_evidence": "not_evaluated",
        "decision": "HOLD",
        "hold_reason": "operator_staging_evidence_and_sign_off_required",
        "publish_authorized": False,
    }
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
