"""SQLite-backed project configuration revisions for the local application boundary."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from threading import RLock
from typing import Any
from uuid import uuid4

from mandor_lab.config import ConfigRegistry, ConfigRevision, ConfigValidationError, _timestamp
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability import AuditLog
from mandor_lab.observability.redaction import redact
from mandor_lab.storage.sqlite import SQLiteStore

_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_MAX_BYTES = 65_536
_MAX_VERSION = 2**63 - 1
_SELECT = """
SELECT r.project_id, r.revision_id, r.version, r.payload_json, r.created_at,
       CASE WHEN a.revision_id = r.revision_id THEN 'active'
            WHEN r.was_active = 1 THEN 'retired' ELSE 'draft' END AS state
FROM project_config_revisions AS r
LEFT JOIN project_config_active AS a ON a.project_id = r.project_id
"""


@dataclass(frozen=True, slots=True, eq=False)
class _DetachedPayload(Mapping[str, Any]):
    """Do not expose mutable aliases of the revision, even inside nested JSON."""

    _value: dict[str, Any] = field(repr=False)

    def __getitem__(self, key: str) -> Any:
        return deepcopy(self._value[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._value)

    def __len__(self) -> int:
        return len(self._value)


def _encoded_payload(payload: Mapping[str, Any]) -> tuple[str, _DetachedPayload]:
    if not isinstance(payload, Mapping):
        raise ConfigValidationError("configuration payload must be a JSON object")
    try:
        wire = json.dumps(
            dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        )
        if len(wire) > _MAX_BYTES:
            raise ConfigValidationError("configuration payload exceeds 64 KiB")
        normalized = json.loads(wire)
        safe = redact(normalized)
    except ConfigValidationError:
        raise
    except (TypeError, ValueError, RecursionError):
        raise ConfigValidationError("configuration payload must be bounded JSON") from None
    if safe != normalized:
        raise ConfigValidationError("sensitive configuration values are not accepted in SQLite")
    return wire, _DetachedPayload(normalized)


def _from_row(row: sqlite3.Row) -> ConfigRevision:
    try:
        value = json.loads(row["payload_json"])
        _, payload = _encoded_payload(value)
        return ConfigRevision(
            revision_id=row["revision_id"],
            project_id=row["project_id"],
            version=row["version"],
            payload=payload,
            created_at=row["created_at"],
            state=row["state"],
        )
    except (TypeError, ValueError, RecursionError):
        raise ConfigValidationError("stored configuration revision is unavailable") from None


def _note(
    connection: sqlite3.Connection,
    action: str,
    revision: ConfigRevision,
    *,
    generation: int | None = None,
) -> None:
    details = {"revision_id": revision.revision_id, "version": revision.version}
    if generation is not None:
        details["generation"] = generation
    AuditLog().append(
        connection, audit_id=f"config-revision:{uuid4().hex}", project_id=revision.project_id,
        actor_id="local-config-registry", action=f"config_revision.{action}", payload=details,
    )


def _pointer(connection: sqlite3.Connection, project_id: str) -> tuple[str, int] | None:
    row = connection.execute(
        "SELECT revision_id, generation FROM project_config_active WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    return (row["revision_id"], row["generation"]) if row is not None else None


class SQLiteConfigRegistry(ConfigRegistry):
    """Preserve the registry contract with project-local immutable SQLite snapshots.

    A bound instance never inspects another project. An unbound instance is for the
    existing local multi-project composition, not an authorization mechanism.
    """

    def __init__(self, store: SQLiteStore, *, bound_project_id: str | None = None) -> None:
        self.store = store
        self._lock = RLock()
        if bound_project_id is not None and (
            not isinstance(bound_project_id, str) or not _PROJECT.fullmatch(bound_project_id)
        ):
            raise ConfigValidationError("invalid configuration project scope")
        self._bound_project = bound_project_id

    def _scope(self, project_id: str) -> None:
        if not isinstance(project_id, str) or not _PROJECT.fullmatch(project_id):
            raise ConfigValidationError("invalid configuration project scope")
        if self._bound_project is not None and project_id != self._bound_project:
            raise DomainError(ErrorCode.FORBIDDEN, "Configuration unavailable outside project scope")

    @staticmethod
    def _get(
        connection: sqlite3.Connection, project_id: str, revision_id: str,
    ) -> ConfigRevision | None:
        row = connection.execute(
            _SELECT + " WHERE r.project_id = ? AND r.revision_id = ?", (project_id, revision_id),
        ).fetchone()
        return _from_row(row) if row is not None else None

    def create_revision(
        self,
        *,
        project_id: str,
        revision_id: str,
        version: int,
        payload: Mapping[str, Any],
    ) -> ConfigRevision:
        self._scope(project_id)
        if revision_id == "default":
            raise ConfigValidationError("default is reserved for legacy run configuration")
        if type(version) is not int or not 1 <= version <= _MAX_VERSION:
            raise ConfigValidationError("configuration version must be a positive SQLite integer")
        wire, detached = _encoded_payload(payload)
        revision = ConfigRevision(
            revision_id=revision_id, project_id=project_id, version=version,
            payload=detached, created_at=_timestamp(),
        )
        with self._lock, self.store.transaction(immediate=True) as con:
            project = con.execute(
                "SELECT 1 FROM projects WHERE project_id = ?", (project_id,),
            ).fetchone()
            if project is None:
                raise ConfigValidationError("configuration project was not found")
            if con.execute(
                "SELECT 1 FROM project_config_revisions WHERE project_id = ? AND revision_id = ?",
                (project_id, revision_id),
            ).fetchone():
                raise ConfigValidationError("revision_id already exists in project")
            if con.execute(
                "SELECT 1 FROM project_config_revisions WHERE project_id = ? AND version = ?",
                (project_id, version),
            ).fetchone():
                raise ConfigValidationError("version already exists in project")
            con.execute(
                """INSERT INTO project_config_revisions
                       (project_id, revision_id, version, payload_json, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (project_id, revision_id, version, wire, revision.created_at),
            )
            _note(con, "create", revision)
        return revision

    def get(self, project_id: str, revision_id: str) -> ConfigRevision | None:
        self._scope(project_id)
        with self._lock, self.store.transaction() as con:
            return self._get(con, project_id, revision_id)

    def list_revisions(self, project_id: str) -> tuple[ConfigRevision, ...]:
        self._scope(project_id)
        with self._lock, self.store.transaction() as con:
            rows = con.execute(
                _SELECT + " WHERE r.project_id = ? ORDER BY r.version, r.revision_id",
                (project_id,),
            )
            return tuple(_from_row(row) for row in rows)

    def active(self, project_id: str) -> ConfigRevision | None:
        self._scope(project_id)
        with self._lock, self.store.transaction() as con:
            pointer = _pointer(con, project_id)
            return self._get(con, project_id, pointer[0]) if pointer is not None else None

    def _observe_pointer(self, project_id: str) -> tuple[str, int] | None:
        with self.store.transaction() as con:
            return _pointer(con, project_id)

    def _move(self, project_id: str, revision_id: str, *, action: str) -> ConfigRevision:
        self._scope(project_id)
        with self._lock:
            observed = self._observe_pointer(project_id)
            with self.store.transaction(immediate=True) as con:
                current = _pointer(con, project_id)
                revision = self._get(con, project_id, revision_id)
                if revision is None:
                    raise ConfigValidationError("configuration revision was not found")
                if current is not None and current[0] == revision_id:
                    return revision  # Same target: no generation change or second audit record.
                stale = DomainError(ErrorCode.CONFIG_CONFLICT, "Active configuration changed")
                if current != observed:
                    raise stale
                if current is None:
                    generation = 1
                    con.execute(
                        """INSERT INTO project_config_active (project_id, revision_id, generation)
                           VALUES (?, ?, ?)""",
                        (project_id, revision_id, generation),
                    )
                else:
                    generation = current[1] + 1
                    if generation > _MAX_VERSION:
                        raise DomainError(
                            ErrorCode.CONFIG_CONFLICT, "Configuration generation exhausted",
                        )
                    changed = con.execute(
                        """UPDATE project_config_active SET revision_id = ?, generation = ?
                           WHERE project_id = ? AND revision_id = ? AND generation = ?""",
                        (revision_id, generation, project_id, *current),
                    ).rowcount
                    if changed != 1:
                        raise stale
                con.execute(
                    """UPDATE project_config_revisions SET was_active = 1
                       WHERE project_id = ? AND revision_id = ?""",
                    (project_id, revision_id),
                )
                _note(con, action, revision, generation=generation)
                return ConfigRevision(
                    revision.revision_id, revision.project_id, revision.version, revision.payload,
                    revision.created_at, "active",
                )

    def activate(self, project_id: str, revision_id: str) -> ConfigRevision:
        return self._move(project_id, revision_id, action="activate")

    def rollback(self, project_id: str, revision_id: str) -> ConfigRevision:
        return self._move(project_id, revision_id, action="rollback")

    def create_run_with_active_config(
        self,
        run_id: str,
        project_id: str,
        task_id: str,
        *,
        requested_revision: str | None,
        workflow_id: str,
        workflow_version: str,
        engine_id: str,
        engine_version: str,
        state: str,
    ) -> None:
        """Validate and pin active config in the same SQLite write as the run."""
        self._scope(project_id)
        with self._lock, self.store.transaction(immediate=True) as con:
            pointer = _pointer(con, project_id)
            pinned = "default"
            if pointer is not None:
                revision = self._get(con, project_id, pointer[0])
                if revision is None:
                    raise ConfigValidationError("stored configuration revision is unavailable")
                pinned = revision.revision_id
            if requested_revision is not None and requested_revision != pinned:
                raise DomainError(ErrorCode.CONFIG_CONFLICT, "Run configuration is not active")
            self.store._insert_run(
                con, run_id, project_id, task_id, workflow_id=workflow_id,
                workflow_version=workflow_version, engine_id=engine_id,
                engine_version=engine_version, config_revision_id=pinned, state=state,
            )
