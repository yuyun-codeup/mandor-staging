"""Observe a disposable, provider-disabled Mandor target without changing it."""

from __future__ import annotations

import argparse
import json
import sqlite3
import stat
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.config import ConfigValidationError
from mandor_lab.config_sqlite import SQLiteConfigRegistry
from mandor_lab.storage.sqlite import MIGRATIONS, SQLiteStore

_PROJECT = "fixture-observed-project"
_OTHER = "fixture-neighbor-project"
_CASES = (
    "healthy", "missing-target", "missing-project", "missing-config", "malformed-target",
    "malformed-config", "unsupported-schema", "broken-graph", "foreign-scope",
)
_EXPECTED_MIGRATIONS = tuple(version for version, _ in MIGRATIONS)
_CORE_CHECKS = ("target", "project_scope", "schema", "integrity", "active_config")

# These relationships are checked for the selected project only. A parent row
# belonging to another project does not satisfy an expected relationship.
_SCOPED_INTEGRITY = """
SELECT NOT (
    EXISTS (
        SELECT 1 FROM main.runs AS r WHERE r.project_id = :project
          AND NOT EXISTS (
            SELECT 1 FROM main.tasks AS t
            WHERE t.project_id = r.project_id AND t.task_id = r.task_id
          )
    ) OR EXISTS (
        SELECT 1 FROM main.steps AS s WHERE s.project_id = :project
          AND NOT EXISTS (
            SELECT 1 FROM main.runs AS r
            WHERE r.project_id = s.project_id AND r.run_id = s.run_id
          )
    ) OR EXISTS (
        SELECT 1 FROM main.project_config_active AS a WHERE a.project_id = :project
          AND (
            typeof(a.generation) <> 'integer' OR a.generation < 1 OR NOT EXISTS (
              SELECT 1 FROM main.project_config_revisions AS r
              WHERE r.project_id = a.project_id AND r.revision_id = a.revision_id
            )
          )
    ) OR EXISTS (
        SELECT 1 FROM main.runs AS r WHERE r.project_id = :project AND r.config_revision_id <> 'default'
          AND NOT EXISTS (
            SELECT 1 FROM main.project_config_revisions AS c
            WHERE c.project_id = r.project_id AND c.revision_id = r.config_revision_id
          )
    )
)
"""


@dataclass(frozen=True)
class _DisposableTarget:
    directory: Path
    bound_project: str = _PROJECT

    @property
    def database(self) -> Path:
        return self.directory / "operator-preflight.sqlite"


def _status(state: str, reason_code: str, **details: object) -> dict[str, object]:
    return {"state": state, "reason_code": reason_code, **details}


def _report() -> dict:
    checks = {name: _status("unknown", "not_observed") for name in _CORE_CHECKS}
    # ReadinessInput and dashboard fixture audit signals are not authoritative
    # runtime brake state. There is no local source to consult on this path.
    checks["emergency_brake"] = _status("unknown", "no_authoritative_local_brake_source")
    return {
        "schema_version": 1, "evidence": "disposable-local-observation", "provider_mode": "disabled",
        "decision": "HOLD", "pilot_authorized": False, "release_authorized": False,
        "publish_authorized": False, "checks": checks,
    }


def _probe(connection: sqlite3.Connection, project: str, checks: dict) -> None:
    # A header/schema read distinguishes an opened SQLite target from invalid bytes.
    connection.execute("SELECT count(*) FROM main.sqlite_schema").fetchone()
    checks["target"] = _status("observed", "opened_read_only")
    try:
        project_row = connection.execute(
            "SELECT 1 FROM main.projects WHERE project_id = ?", (project,)
        ).fetchone()
    except sqlite3.Error:
        checks["project_scope"] = _status("unknown", "project_scope_unavailable")
        return
    if project_row is None:
        checks["project_scope"] = _status("missing", "bound_project_missing")
        return
    checks["project_scope"] = _status("observed", "bound_project_present")
    sqlite_version = connection.execute("SELECT sqlite_version()").fetchone()[0]
    try:
        seen = tuple(row[0] for row in connection.execute(
            "SELECT version FROM main.schema_migrations ORDER BY version"
        ))
    except sqlite3.Error:
        checks["schema"] = _status("unknown", "schema_version_unavailable", sqlite_version=sqlite_version)
        return
    if seen != _EXPECTED_MIGRATIONS:
        checks["schema"] = _status("unknown", "schema_version_mismatch", sqlite_version=sqlite_version)
        return
    checks["schema"] = _status(
        "observed", "schema_matches_checkout", sqlite_version=sqlite_version, migration_version=seen[-1],
    )
    try:
        physical_ok = [row[0] for row in connection.execute("PRAGMA main.integrity_check(1)")] == ["ok"]
        scoped_ok = connection.execute(_SCOPED_INTEGRITY, {"project": project}).fetchone()[0] == 1
    except sqlite3.Error:
        checks["integrity"] = _status("unknown", "integrity_unavailable")
        return
    if not (physical_ok and scoped_ok):
        reason = "scoped_relationship_mismatch" if physical_ok else "storage_integrity_failed"
        checks["integrity"] = _status("unknown", reason)
        return
    checks["integrity"] = _status("observed", "physical_and_scoped_checks_match")

    # Wrap the already-open read-only connection. SQLiteStore.open() would run
    # migrations and is deliberately never used for the check phase.
    registry = SQLiteConfigRegistry(SQLiteStore(connection), bound_project_id=project)
    try:
        revision = registry.active(project)
    except ConfigValidationError:
        checks["active_config"] = _status("unknown", "stored_config_invalid")
        return
    except sqlite3.Error:
        checks["active_config"] = _status("unknown", "stored_config_unavailable")
        return
    if revision is None:
        checks["active_config"] = _status("missing", "active_config_missing")
        return
    if revision.project_id != project or revision.state != "active":
        checks["active_config"] = _status("unknown", "active_config_scope_mismatch")
        return
    checks["active_config"] = _status("observed", "active_revision_read", revision_version=revision.version)


def _observe(target: _DisposableTarget, *, requested_project: str) -> dict:
    report = _report()
    checks = report["checks"]
    if requested_project != target.bound_project:
        checks["project_scope"] = _status("unknown", "foreign_scope_denied")
        return report
    path = target.database
    try:
        info = path.lstat()
    except FileNotFoundError:
        checks["target"] = _status("missing", "disposable_target_missing")
        return report
    except OSError:
        checks["target"] = _status("unknown", "disposable_target_unavailable")
        return report
    if not stat.S_ISREG(info.st_mode):
        checks["target"] = _status("unknown", "disposable_target_not_regular")
        return report
    # The target is a closed fixture snapshot. Never silently ignore outstanding
    # WAL or rollback-journal state with immutable mode.
    sidecars = (path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))
    if any(sidecar.is_symlink() or sidecar.exists() for sidecar in sidecars):
        checks["target"] = _status("unknown", "disposable_target_not_quiescent")
        return report
    uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1, isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            _probe(connection, requested_project, checks)
    except (sqlite3.Error, OSError):
        checks["target"] = _status("unknown", "disposable_target_unreadable")
    return report


def _seed_project(store: SQLiteStore, project: str, *, revision_version: int | None) -> None:
    store.create_project(project, "Disposable project")
    registry = SQLiteConfigRegistry(store, bound_project_id=project)
    if revision_version is not None:
        revision_id = "fixture-config"
        registry.create_revision(
            project_id=project, revision_id=revision_id, version=revision_version,
            payload={"fixture_profile": "provider-disabled"},
        )
        registry.activate(project, revision_id)
    task_id, run_id = f"{project}-task", f"{project}-run"
    store.create_task(task_id, project, "Disposable task")
    registry.create_run_with_active_config(
        run_id, project, task_id, requested_revision=None, workflow_id="default",
        workflow_version="1", engine_id="builtin", engine_version="1", state="running",
    )
    store.create_step(f"{project}-step", project, run_id, state="ready")


def _provision(target: _DisposableTarget, case: str) -> None:
    """Create only the owned temporary target; no existing database is accepted."""
    if case == "missing-target":
        return
    if case == "malformed-target":
        with target.database.open("xb") as handle:
            handle.write(b"deliberately invalid disposable sqlite fixture")
        return
    # Reserve the path exclusively before asking SQLite to initialize it.
    with target.database.open("xb"):
        pass
    with SQLiteStore.open(target.database) as store:
        _seed_project(store, _OTHER, revision_version=29)
        if case != "missing-project":
            _seed_project(store, target.bound_project, revision_version=None if case == "missing-config" else 7)
        if case == "malformed-config":
            with store.transaction(immediate=True) as con:
                con.execute(
                    "UPDATE project_config_revisions SET payload_json = ? WHERE project_id = ?",
                    ('{"incomplete_fixture_config":', target.bound_project),
                )
        if case == "unsupported-schema":
            with store.transaction(immediate=True) as con:
                con.execute("DELETE FROM schema_migrations WHERE version = ?", (_EXPECTED_MIGRATIONS[-1],))
        if case == "broken-graph":
            # Only in this deliberate disposable negative fixture.
            store._connection.execute("PRAGMA foreign_keys = OFF")
            with store.transaction(immediate=True) as con:
                con.execute(
                    "UPDATE runs SET task_id = ? WHERE project_id = ?",
                    (f"{_OTHER}-task", target.bound_project),
                )
        store._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()


def run_preflight(case: str = "healthy") -> dict:
    """Start, observe read-only, and stop a self-owned disposable target."""
    if case not in _CASES:
        raise ValueError("unknown disposable fixture case")
    with TemporaryDirectory(prefix="mandor-observed-preflight-") as directory:
        target = _DisposableTarget(Path(directory))
        _provision(target, case)
        return _observe(target, requested_project=_OTHER if case == "foreign-scope" else target.bound_project)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("only a predefined disposable fixture case is accepted")


def main() -> int:
    parser = _ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--case", choices=_CASES, default="healthy")
    try:
        args = parser.parse_args()
    except ValueError:
        print("Invalid disposable preflight arguments.", file=sys.stderr)
        return 2
    try:
        report = run_preflight(args.case)
    except Exception:  # noqa: BLE001 - never surface raw storage/error details
        report = _report()
        report["checks"]["target"] = _status("unknown", "disposable_target_unavailable")
    print(json.dumps(report, sort_keys=True))
    return 0 if all(report["checks"][name]["state"] == "observed" for name in _CORE_CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
