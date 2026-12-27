"""Scoped plugin configuration, append-only revisions and immutable run pins."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Self

from mandor.project_access import AccessDeniedError, ProjectAccessController, Role

from .catalog import LIVE, OPERATOR, catalog_manifest, checked_config
from .models import (
    PluginAuditEntry,
    PluginBinding,
    PluginError,
    PluginManifest,
    PluginPrincipal,
    parse_json,
    scope_id,
)

_APP_ID = 0x4D505201
_SCHEMA = (
    """CREATE TABLE plugin_revisions(
        project_id TEXT NOT NULL, plugin_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
        state TEXT NOT NULL CHECK(state IN ('enabled','disabled','uninstalled')),
        manifest TEXT NOT NULL, config TEXT NOT NULL,
        PRIMARY KEY(project_id,plugin_id,revision))""",
    """CREATE TABLE plugin_pins(
        project_id TEXT NOT NULL, run_id TEXT NOT NULL, plugin_id TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(project_id,run_id,plugin_id), FOREIGN KEY(project_id,plugin_id,revision)
        REFERENCES plugin_revisions(project_id,plugin_id,revision))""",
    """CREATE TABLE plugin_audit(
        project_id TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence>0),
        plugin_id TEXT NOT NULL, revision INTEGER NOT NULL, actor_id TEXT NOT NULL, role TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('install','configure','enable','disable','uninstall','rollback','pin')),
        PRIMARY KEY(project_id,sequence), FOREIGN KEY(project_id,plugin_id,revision)
        REFERENCES plugin_revisions(project_id,plugin_id,revision))""",
)


_ADMISSIONS = """CREATE TABLE plugin_admissions(
    project_id TEXT NOT NULL, run_id TEXT NOT NULL, plugin_id TEXT NOT NULL,
    revision INTEGER NOT NULL, target_sha256 TEXT NOT NULL, actor_id TEXT NOT NULL,
    receipt_scope_sha256 TEXT,
    PRIMARY KEY(project_id,run_id,plugin_id),
    FOREIGN KEY(project_id,run_id,plugin_id) REFERENCES plugin_pins(project_id,run_id,plugin_id),
    FOREIGN KEY(project_id,plugin_id,revision) REFERENCES plugin_revisions(project_id,plugin_id,revision))"""


def _version(value: object, *, zero: bool = False) -> int:
    minimum = 0 if zero else 1
    if type(value) is not int or not minimum <= value < 2**63 - 1:
        raise PluginError("invalid_revision")
    return value


def _owned_file(path: Path, *, create: bool) -> None:
    # The directory is operator-owned/trusted; this is not a hostile-filesystem sandbox.
    if create:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o022
        or (hasattr(os, "getuid") and info.st_uid != os.getuid())
    ):
        raise PluginError("untrusted_store")


class PluginRegistry:
    """Dedicated operator-selected database, never the application's primary database."""

    def __init__(
        self,
        path: Path | str,
        *,
        access: ProjectAccessController,
        read_only: bool = False,
        create: bool = True,
    ):
        self._access = access
        self._read_only = read_only
        db: sqlite3.Connection | None = None
        try:
            target = Path(path)
            _owned_file(target, create=create and not read_only)
            mode = "ro" if read_only else "rw"
            db = sqlite3.connect(
                f"{target.resolve(strict=True).as_uri()}?mode={mode}",
                uri=True,
                isolation_level=None,
            )
            self._db = db
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            if read_only:
                db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
            app = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if app == _APP_ID and version in (1, 2, 3):
                tables = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
                }
                expected = {"plugin_revisions", "plugin_pins", "plugin_audit"}
                if version >= 2:
                    expected.add("plugin_admissions")
                if tables != expected:
                    raise PluginError("unrecognized_store")
                if version == 1 and not read_only:
                    db.execute(_ADMISSIONS)
                    db.execute("PRAGMA user_version=3")
                if version == 2 and not read_only:
                    db.execute("ALTER TABLE plugin_admissions ADD COLUMN receipt_scope_sha256 TEXT")
                    db.execute("PRAGMA user_version=3")
            elif (
                create
                and not read_only
                and app == 0
                and version == 0
                and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            ):
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA application_id={_APP_ID}")
                db.execute(_ADMISSIONS)
                db.execute("PRAGMA user_version=3")
            else:
                raise PluginError("unrecognized_store")
            db.commit()
        except (OSError, sqlite3.Error, PluginError) as error:
            if db is not None:
                db.close()
            if isinstance(error, PluginError):
                raise
            raise PluginError("store_unavailable") from None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def _authorize(self, who: PluginPrincipal, project: str, action: str) -> None:
        if type(who) is not PluginPrincipal:
            raise PluginError("access_denied")
        scope_id(project)
        try:
            self._access.authorize(
                who.project_id,
                actor_id=who.actor_id,
                role=who.role,
                action=action,
                target_project_id=project,
            )
        except AccessDeniedError:
            raise PluginError("access_denied") from None

    @contextmanager
    def _write(self) -> Iterator[None]:
        if self._read_only:
            raise PluginError("read_only")
        try:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        except sqlite3.Error:
            raise PluginError("store_unavailable") from None

    @staticmethod
    def _binding(row: sqlite3.Row) -> PluginBinding:
        manifest = PluginManifest.from_dict(parse_json(row["manifest"]))
        config = parse_json(row["config"])
        if (
            manifest.id != row["plugin_id"]
            or type(config) is not dict
            or row["state"] not in {"enabled", "disabled", "uninstalled"}
            or set(config) != set(manifest.required_config)
            or any(type(v) is not str for v in config.values())
        ):
            raise PluginError("invalid_record")
        return PluginBinding(
            manifest,
            scope_id(row["project_id"]),
            _version(row["revision"]),
            row["state"],
            tuple(sorted(config.items())),
        )

    def _latest(self, project: str, plugin: str) -> PluginBinding | None:
        row = self._db.execute(
            "SELECT * FROM plugin_revisions WHERE project_id=? AND plugin_id=? "
            "ORDER BY revision DESC LIMIT 1",
            (project, plugin),
        ).fetchone()
        return self._binding(row) if row is not None else None

    def _at(self, project: str, plugin: str, revision: int) -> PluginBinding:
        row = self._db.execute(
            "SELECT * FROM plugin_revisions WHERE project_id=? AND plugin_id=? AND revision=?",
            (project, plugin, _version(revision)),
        ).fetchone()
        if row is None:
            raise PluginError("revision_not_found")
        return self._binding(row)

    def _append(
        self,
        who: PluginPrincipal,
        action: str,
        previous: int,
        project: str,
        manifest: PluginManifest,
        state: str,
        config: tuple[tuple[str, str], ...],
    ) -> PluginBinding:
        binding = PluginBinding(manifest, project, _version(previous + 1), state, config)
        self._db.execute(
            "INSERT INTO plugin_revisions(project_id,plugin_id,revision,state,manifest,config) "
            "VALUES (?,?,?,?,?,?)",
            (
                project,
                manifest.id,
                binding.revision,
                state,
                json.dumps(manifest.safe_dict()),
                json.dumps(dict(config)),
            ),
        )
        self._record_audit(who, binding, action)
        return binding

    def _record_audit(self, who: PluginPrincipal, binding: PluginBinding, action: str) -> None:
        # Caller holds the same BEGIN IMMEDIATE transaction as the mutation. Sequences are
        # project-local: neither the cursor nor its gaps reveal activity in a different project.
        previous = self._db.execute(
            "SELECT COALESCE(MAX(sequence), 0) FROM plugin_audit WHERE project_id=?",
            (binding.project_id,),
        ).fetchone()[0]
        result = self._db.execute(
            "INSERT INTO plugin_audit(project_id,sequence,plugin_id,revision,actor_id,role,action) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                binding.project_id,
                _version(previous + 1),
                binding.manifest.id,
                binding.revision,
                who.actor_id,
                who.role.value,
                action,
            ),
        )
        if result.rowcount != 1:
            raise PluginError("audit_unavailable")

    def audit(
        self, who: PluginPrincipal, project: str, *, after: int = 0, limit: int = 50
    ) -> tuple[PluginAuditEntry, ...]:
        """Cursor-based committed mutation records; only trusted project auditors/admins may read."""
        self._authorize(who, project, "audit")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise PluginError("invalid_limit")
        rows = self._db.execute(
            "SELECT sequence,plugin_id,revision,actor_id,role,action FROM plugin_audit "
            "WHERE project_id=? AND sequence>? ORDER BY sequence LIMIT ?",
            (project, _version(after, zero=True), limit),
        )
        entries = []
        for row in rows:
            if row["role"] not in {item.value for item in Role} or row["action"] not in {
                "install",
                "configure",
                "enable",
                "disable",
                "uninstall",
                "rollback",
                "pin",
            }:
                raise PluginError("invalid_record")
            entries.append(
                PluginAuditEntry(
                    project,
                    _version(row["sequence"]),
                    scope_id(row["plugin_id"]),
                    _version(row["revision"]),
                    scope_id(row["actor_id"]),
                    row["role"],
                    row["action"],
                )
            )
        return tuple(entries)

    def install(
        self,
        who: PluginPrincipal,
        project: str,
        manifest: PluginManifest,
        config: object,
        *,
        expected_revision: int = 0,
    ) -> PluginBinding:
        self._authorize(who, project, "configure")
        if type(manifest) is not PluginManifest:
            raise PluginError("invalid_manifest")
        if manifest != catalog_manifest(manifest.id):
            raise PluginError("manifest_mismatch")
        refs = checked_config(manifest, config)
        with self._write():
            old = self._latest(project, manifest.id)
            if old is not None and old.state != "uninstalled":
                raise PluginError("already_installed")
            previous = old.revision if old else 0
            if previous != _version(expected_revision, zero=True):
                raise PluginError("revision_conflict")
            return self._append(who, "install", previous, project, manifest, "disabled", refs)

    def inspect(self, who: PluginPrincipal, project: str, plugin: str) -> PluginBinding:
        self._authorize(who, project, "read")
        catalog_manifest(plugin)
        found = self._latest(project, plugin)
        if found is None:
            raise PluginError("not_installed")
        return found

    def list(self, who: PluginPrincipal, project: str) -> tuple[PluginBinding, ...]:
        self._authorize(who, project, "read")
        rows = self._db.execute(
            "SELECT r.* FROM plugin_revisions AS r JOIN (SELECT plugin_id, MAX(revision) AS rev "
            "FROM plugin_revisions WHERE project_id=? GROUP BY plugin_id) AS last "
            "ON r.plugin_id=last.plugin_id AND r.revision=last.rev "
            "WHERE r.project_id=? AND r.state!='uninstalled' ORDER BY r.plugin_id",
            (project, project),
        )
        return tuple(self._binding(row) for row in rows)

    def change(
        self,
        who: PluginPrincipal,
        project: str,
        plugin: str,
        action: str,
        *,
        expected_revision: int,
        config: object | None = None,
        target_revision: int | None = None,
    ) -> PluginBinding:
        """Rollback restores old configuration, never an old enabled state or an uninstall."""
        self._authorize(who, project, "configure")
        manifest = catalog_manifest(plugin)
        if (
            action not in ("enable", "disable", "uninstall", "configure", "rollback")
            or (action == "configure") != (config is not None)
            or (action == "rollback") != (target_revision is not None)
        ):
            raise PluginError("invalid_operation")
        with self._write():
            old = self._latest(project, plugin)
            if old is None or old.state == "uninstalled":
                raise PluginError("not_installed")
            if _version(expected_revision) != old.revision:
                raise PluginError("revision_conflict")
            if old.manifest != manifest:
                raise PluginError("manifest_mismatch")
            new_config = checked_config(manifest, dict(old.config))
            state = old.state
            if action == "configure":
                new_config = checked_config(manifest, config)
            elif action == "rollback":
                target = self._at(project, plugin, target_revision)
                if target.state == "uninstalled" or target.manifest != manifest:
                    raise PluginError("incompatible_revision")
                new_config = checked_config(manifest, dict(target.config))
            else:
                state = {"enable": "enabled", "disable": "disabled", "uninstall": "uninstalled"}[
                    action
                ]
            if new_config == old.config and state == old.state:
                return old
            return self._append(who, action, old.revision, project, manifest, state, new_config)

    def require(
        self, who: PluginPrincipal, project: str, plugin: str, capability: str
    ) -> PluginBinding:
        """Read-only capability boundary, never a remote action, credential or release permission."""
        binding = self.inspect(who, project, plugin)
        manifest = catalog_manifest(plugin)
        if binding.manifest != manifest:
            raise PluginError("manifest_mismatch")
        if binding.state != "enabled":
            raise PluginError("not_enabled")
        if type(capability) is not str or capability not in manifest.capabilities:
            raise PluginError("capability_denied")
        checked_config(manifest, dict(binding.config))
        return binding

    def snapshot(self, who: PluginPrincipal, project: str, run: str, plugin: str) -> PluginBinding:
        """Read historical data even after uninstall; the result cannot authorize adapter use."""
        self._authorize(who, project, "read")
        scope_id(run)
        if type(plugin) is not str:
            raise PluginError("unknown_plugin")
        row = self._db.execute(
            "SELECT revision FROM plugin_pins WHERE project_id=? AND run_id=? AND plugin_id=?",
            (project, run, plugin),
        ).fetchone()
        if row is None:
            raise PluginError("pin_not_found")
        return self._at(project, plugin, row["revision"])

    def pin(self, who: PluginPrincipal, project: str, run: str, plugin: str) -> PluginBinding:
        self._authorize(who, project, "run")
        scope_id(run)
        manifest = catalog_manifest(plugin)
        with self._write():
            try:
                return self.snapshot(who, project, run, plugin)
            except PluginError as error:
                if error.reason != "pin_not_found":
                    raise
            binding = self.require(who, project, plugin, manifest.capabilities[0])
            self._db.execute(
                "INSERT INTO plugin_pins(project_id,run_id,plugin_id,revision) VALUES (?,?,?,?)",
                (project, run, plugin, binding.revision),
            )
            self._record_audit(who, binding, "pin")
            return binding

    def live_pin(self, who: PluginPrincipal, project: str, run: str, plugin: str, revision: int):
        self._authorize(who, project, "run")
        if type(plugin) is not str or plugin not in LIVE:
            raise PluginError("capability_denied")
        live = self.require(who, project, plugin, LIVE[plugin])
        pinned = self.snapshot(who, project, run, plugin)
        if live != pinned or live.revision != _version(revision):
            raise PluginError("stale_pin")
        if dict(live.config) != {"mode_ref": OPERATOR}:
            raise PluginError("offline_only")
        return live

    def admit_live(self, who: PluginPrincipal, project: str, run: str, plugin: str,
                   revision: int, target: str, *, scope_sha256: str) -> dict[str, object]:
        """Serialize admission with rollback/disable; do not hold locks over external I/O."""
        if type(target) is not str or not re.fullmatch("[0-9a-f]{64}", target):
            raise PluginError("invalid_target")
        if type(scope_sha256) is not str or not re.fullmatch("[0-9a-f]{64}", scope_sha256):
            raise PluginError("invalid_receipt_scope")
        with self._write():
            self.live_pin(who, project, run, plugin, revision)
            row = self._db.execute(
                "SELECT revision,target_sha256,actor_id,receipt_scope_sha256 FROM plugin_admissions "
                "WHERE project_id=? AND run_id=? AND plugin_id=?", (project, run, plugin)
            ).fetchone()
            if row is not None:
                if (row["revision"], row["target_sha256"], row["actor_id"]) != (revision, target, who.actor_id):
                    raise PluginError("admission_conflict")
                if row["receipt_scope_sha256"] != scope_sha256:
                    raise PluginError("receipt_scope_unconfirmed")
            else:
                self._db.execute(
                    "INSERT INTO plugin_admissions(project_id,run_id,plugin_id,revision,target_sha256,actor_id,receipt_scope_sha256)"
                    " VALUES(?,?,?,?,?,?,?)", (project, run, plugin, revision, target, who.actor_id, scope_sha256),
                )
            return {"source": "local_plugin_admission", "project_id": project, "run_key": run,
                    "plugin_id": plugin, "revision": revision, "capability": LIVE[plugin],
                    "actor_id": who.actor_id, "receipt_scope_sha256": scope_sha256, "target_sha256": target, "reused": row is not None,
                    "publish_authorized": False, "release_authorized": False}

    def admission(self, who: PluginPrincipal, project: str, run: str, plugin: str) -> dict:
        """Read historical admission, not proof of execution. Never consult credentials."""
        self._authorize(who, project, "audit")
        scope_id(run)
        if plugin not in LIVE:
            raise PluginError("capability_denied")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version == 1:
            raise PluginError("admission_not_found")
        selector = "receipt_scope_sha256" if version >= 3 else "NULL AS receipt_scope_sha256"
        row = self._db.execute(
            f"SELECT revision,target_sha256,actor_id,{selector} FROM plugin_admissions "
            "WHERE project_id=? AND run_id=? AND plugin_id=?", (project, run, plugin),
        ).fetchone()
        if row is None:
            raise PluginError("admission_not_found")
        if (self.snapshot(who, project, run, plugin).revision != _version(row["revision"])
            or not isinstance(row["target_sha256"], str)
            or not re.fullmatch("[0-9a-f]{64}", row["target_sha256"])):
            raise PluginError("invalid_record")
        witness = row["receipt_scope_sha256"]
        if witness is not None and (type(witness) is not str or not re.fullmatch("[0-9a-f]{64}", witness)):
            raise PluginError("invalid_record")
        return {"source": "local_plugin_admission", "project_id": project, "run_key": run,
                "receipt_scope_sha256": witness,
                "plugin_id": plugin, "revision": row["revision"], "capability": LIVE[plugin],
                "actor_id": scope_id(row["actor_id"]), "target_sha256": row["target_sha256"],
                "publish_authorized": False, "release_authorized": False}
