"""Provider-neutral fake object storage with content addressing and retention.

This module is deliberately local/fake-only. It does not perform network,
credential, provider, deployment, publish, or production operations.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from mandor.observability.redaction import redact


class ArtifactStoreError(RuntimeError):
    """Base class for safe artifact-store failures."""


class ArtifactNotFound(ArtifactStoreError):
    """Raised when an artifact is absent or outside the project scope."""


class ArtifactIntegrityError(ArtifactStoreError):
    """Raised when content or an expected digest does not match."""


class ArtifactStateError(ArtifactStoreError):
    """Raised when an operation violates artifact lifecycle state."""


class ArtifactRetentionError(ArtifactStateError):
    """Raised when retention or legal hold prevents deletion."""


class ObjectStorage(Protocol):
    """Provider-neutral contract shared by fake and durable local stores.

    Implementations must be project-scoped, content-addressed, idempotent on
    repeated finalization, and fail closed on missing or corrupt bytes.  This
    protocol intentionally has no network, credential, or provider operation.
    """

    def begin_upload(
        self,
        project_id: str,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
    ) -> str: ...

    def write(self, upload_id: str, chunk: bytes | bytearray | memoryview) -> None: ...

    def finalize(self, upload_id: str, *, expected_digest: str | None = None) -> ArtifactHandle: ...

    def put(
        self,
        project_id: str,
        content: bytes | bytearray | memoryview,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
        expected_digest: str | None = None,
    ) -> ArtifactHandle: ...

    def head(self, project_id: str, digest: str) -> ArtifactHandle: ...

    def get(self, project_id: str, digest: str) -> bytes: ...

    def set_hold(self, project_id: str, digest: str, hold: bool) -> ArtifactHandle: ...

    def delete(self, project_id: str, digest: str) -> ArtifactHandle: ...

    def eligible_for_deletion(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]: ...

    def purge_expired(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]: ...

    def audit(self) -> tuple[ArtifactAudit, ...]: ...


def _project_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("project_id must be a non-empty string")
    return value.strip()


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _safe_metadata(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("metadata must be a mapping")
    safe = redact(dict(value))
    try:
        json.dumps(safe, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError) as error:
        raise TypeError("metadata must be JSON serializable") from error
    return safe


@dataclass(frozen=True)
class ArtifactHandle:
    """Safe metadata for a finalized content-addressed artifact."""

    project_id: str
    digest: str
    size: int
    content_type: str
    metadata: Mapping[str, Any]
    finalized_at: datetime
    retention_until: datetime | None
    hold: bool = False
    tombstoned: bool = False

    def safe_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "digest": self.digest,
            "size": self.size,
            "content_type": self.content_type,
            "metadata": _safe_metadata(self.metadata),
            "finalized_at": self.finalized_at.isoformat(),
            "retention_until": (
                self.retention_until.isoformat() if self.retention_until is not None else None
            ),
            "hold": self.hold,
            "tombstoned": self.tombstoned,
        }


@dataclass(frozen=True)
class ArtifactAudit:
    action: str
    project_id: str
    digest: str | None
    occurred_at: datetime
    details: Mapping[str, Any]

    def safe_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "project_id": self.project_id,
            "digest": self.digest,
            "occurred_at": self.occurred_at.isoformat(),
            "details": _safe_metadata(self.details),
        }


@dataclass
class _PendingUpload:
    project_id: str
    content_type: str
    metadata: dict[str, Any]
    retention_until: datetime | None
    hold: bool
    chunks: list[bytes]


@dataclass
class _StoredArtifact:
    handle: ArtifactHandle
    content: bytes


class FakeObjectStorage:
    """Deterministic in-memory object storage for local and contract tests."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._uploads: dict[str, _PendingUpload] = {}
        self._objects: dict[tuple[str, str], _StoredArtifact] = {}
        self._audit: list[ArtifactAudit] = []

    def _now(self) -> datetime:
        value = self._clock()
        normalised = _utc(value)
        if normalised is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return normalised

    def _record(
        self,
        action: str,
        project_id: str,
        digest: str | None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self._audit.append(
            ArtifactAudit(action, project_id, digest, self._now(), _safe_metadata(details))
        )

    def begin_upload(
        self,
        project_id: str,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
    ) -> str:
        project = _project_id(project_id)
        if not isinstance(content_type, str) or not content_type.strip():
            raise ValueError("content_type must be a non-empty string")
        if not isinstance(hold, bool):
            raise TypeError("hold must be a boolean")
        upload_id = "upload-" + secrets.token_hex(12)
        self._uploads[upload_id] = _PendingUpload(
            project,
            content_type.strip(),
            _safe_metadata(metadata),
            _utc(retention_until),
            hold,
            [],
        )
        self._record("upload_started", project, None, {"upload_id": upload_id})
        return upload_id

    def write(self, upload_id: str, chunk: bytes | bytearray | memoryview) -> None:
        pending = self._uploads.get(upload_id)
        if pending is None:
            raise ArtifactStateError("upload is unknown or already finalized")
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError("upload content must be bytes-like")
        pending.chunks.append(bytes(chunk))

    def finalize(self, upload_id: str, *, expected_digest: str | None = None) -> ArtifactHandle:
        pending = self._uploads.get(upload_id)
        if pending is None:
            raise ArtifactStateError("upload is unknown or already finalized")
        content = b"".join(pending.chunks)
        digest = hashlib.sha256(content).hexdigest()
        if expected_digest is not None and expected_digest != digest:
            self._record(
                "finalize_rejected",
                pending.project_id,
                digest,
                {"reason": "digest_mismatch"},
            )
            raise ArtifactIntegrityError("expected digest does not match content")
        key = (pending.project_id, digest)
        existing = self._objects.get(key)
        if existing is not None:
            if existing.handle.tombstoned:
                raise ArtifactStateError("tombstoned digest cannot be reused")
            del self._uploads[upload_id]
            self._record("finalize_idempotent", pending.project_id, digest, {})
            return existing.handle

        handle = ArtifactHandle(
            project_id=pending.project_id,
            digest=digest,
            size=len(content),
            content_type=pending.content_type,
            metadata=dict(pending.metadata),
            finalized_at=self._now(),
            retention_until=pending.retention_until,
            hold=pending.hold,
        )
        self._objects[key] = _StoredArtifact(handle, content)
        del self._uploads[upload_id]
        self._record("finalized", pending.project_id, digest, {"size": len(content)})
        return handle

    def put(
        self,
        project_id: str,
        content: bytes | bytearray | memoryview,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
        expected_digest: str | None = None,
    ) -> ArtifactHandle:
        upload_id = self.begin_upload(
            project_id,
            content_type=content_type,
            metadata=metadata,
            retention_until=retention_until,
            hold=hold,
        )
        self.write(upload_id, content)
        return self.finalize(upload_id, expected_digest=expected_digest)

    def _stored(self, project_id: str, digest: str) -> _StoredArtifact:
        key = (_project_id(project_id), digest)
        stored = self._objects.get(key)
        if stored is None or stored.handle.tombstoned:
            raise ArtifactNotFound("artifact was not found")
        return stored

    def head(self, project_id: str, digest: str) -> ArtifactHandle:
        return self._stored(project_id, digest).handle

    def get(self, project_id: str, digest: str) -> bytes:
        return bytes(self._stored(project_id, digest).content)

    def set_hold(self, project_id: str, digest: str, hold: bool) -> ArtifactHandle:
        stored = self._stored(project_id, digest)
        if not isinstance(hold, bool):
            raise TypeError("hold must be a boolean")
        stored.handle = replace(stored.handle, hold=hold)
        self._record("hold_updated", stored.handle.project_id, digest, {"hold": hold})
        return stored.handle

    def _delete(self, stored: _StoredArtifact, *, reason: str) -> ArtifactHandle:
        handle = stored.handle
        stored.handle = replace(handle, tombstoned=True)
        stored.content = b""
        self._record("tombstoned", handle.project_id, handle.digest, {"reason": reason})
        return stored.handle

    def delete(self, project_id: str, digest: str) -> ArtifactHandle:
        stored = self._stored(project_id, digest)
        now = self._now()
        handle = stored.handle
        if handle.hold:
            raise ArtifactRetentionError("legal hold prevents deletion")
        if handle.retention_until is not None and now < handle.retention_until:
            raise ArtifactRetentionError("retention period has not expired")
        return self._delete(stored, reason="explicit")

    def eligible_for_deletion(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]:
        current = _utc(now) if now is not None else self._now()
        assert current is not None
        return tuple(
            stored.handle
            for stored in self._objects.values()
            if not stored.handle.tombstoned
            and not stored.handle.hold
            and stored.handle.retention_until is not None
            and stored.handle.retention_until <= current
        )

    def purge_expired(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]:
        candidates = self.eligible_for_deletion(now=now)
        deleted = []
        for candidate in candidates:
            stored = self._objects[(candidate.project_id, candidate.digest)]
            deleted.append(self._delete(stored, reason="retention_expired"))
        return tuple(deleted)

    def audit(self) -> tuple[ArtifactAudit, ...]:
        return tuple(self._audit)


_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class LocalObjectStorage:
    """Durable provider-neutral object storage backed by SQLite and local files.

    This is the production-shaped local adapter used by the vertical slice. It
    deliberately has no network or credential path. Metadata, upload chunks,
    retention state, and audit records survive reopening the object store;
    finalized bytes are written atomically beneath ``root/objects``.

    ``LocalObjectStorage`` is intentionally not a replacement for a real object
    provider. It is a deterministic adapter contract and rehearsal backend that
    can be swapped for one only after the provider/staging gate is approved.
    """

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS uploads (
        upload_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        content_type TEXT NOT NULL,
        metadata_json TEXT NOT NULL,
        retention_until TEXT,
        hold INTEGER NOT NULL CHECK (hold IN (0, 1)),
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS upload_chunks (
        upload_id TEXT NOT NULL REFERENCES uploads(upload_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
        content BLOB NOT NULL,
        PRIMARY KEY (upload_id, ordinal)
    );
    CREATE TABLE IF NOT EXISTS objects (
        project_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        size INTEGER NOT NULL CHECK (size >= 0),
        content_type TEXT NOT NULL,
        metadata_json TEXT NOT NULL,
        finalized_at TEXT NOT NULL,
        retention_until TEXT,
        hold INTEGER NOT NULL CHECK (hold IN (0, 1)),
        tombstoned INTEGER NOT NULL DEFAULT 0 CHECK (tombstoned IN (0, 1)),
        PRIMARY KEY (project_id, digest)
    );
    CREATE TABLE IF NOT EXISTS audit (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        action TEXT NOT NULL,
        project_id TEXT NOT NULL,
        digest TEXT,
        occurred_at TEXT NOT NULL,
        details_json TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_objects_retention
        ON objects (retention_until, tombstoned, hold);
    """

    def __init__(self, root: str | Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._root = Path(root).expanduser().absolute()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._root.mkdir(parents=True, exist_ok=True)
        if not self._root.is_dir() or self._root.is_symlink():
            raise ValueError("object storage root must be a real directory")
        self._objects_root = self._root / "objects"
        self._objects_root.mkdir(mode=0o700, exist_ok=True)
        if not self._objects_root.is_dir() or self._objects_root.is_symlink():
            raise ValueError("object storage objects path must be a real directory")
        self._database = self._root / "metadata.sqlite"
        with self._connection() as connection:
            connection.executescript(self._SCHEMA)
            connection.commit()

    def _connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._database, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def _now(self) -> datetime:
        value = _utc(self._clock())
        if value is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value

    @staticmethod
    def _timestamp(value: datetime) -> str:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _parse_timestamp(value: str | None) -> datetime | None:
        if value is None:
            return None
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value).astimezone(UTC)

    @staticmethod
    def _digest(value: str) -> str:
        if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
            raise ValueError("digest must be a lowercase SHA-256 hex string")
        return value

    def _object_path(self, project_id: str, digest: str) -> Path:
        project = _project_id(project_id)
        # Project IDs are keys, not path syntax.  Reject separators and dot
        # segments instead of relying on a later resolve() check.
        if project in {".", ".."} or any(character in project for character in "/\\\x00"):
            raise ValueError("project_id contains an unsafe path character")
        return self._objects_root / project / digest

    def _record(
        self,
        connection: sqlite3.Connection,
        action: str,
        project_id: str,
        digest: str | None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        connection.execute(
            "INSERT INTO audit(action, project_id, digest, occurred_at, details_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                action,
                project_id,
                digest,
                self._timestamp(self._now()),
                json.dumps(_safe_metadata(details), sort_keys=True, separators=(",", ":")),
            ),
        )

    @staticmethod
    def _handle(row: sqlite3.Row) -> ArtifactHandle:
        return ArtifactHandle(
            project_id=str(row["project_id"]),
            digest=str(row["digest"]),
            size=int(row["size"]),
            content_type=str(row["content_type"]),
            metadata=json.loads(str(row["metadata_json"])),
            finalized_at=LocalObjectStorage._parse_timestamp(str(row["finalized_at"])),
            retention_until=LocalObjectStorage._parse_timestamp(row["retention_until"]),
            hold=bool(row["hold"]),
            tombstoned=bool(row["tombstoned"]),
        )

    def _row(self, connection: sqlite3.Connection, project_id: str, digest: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM objects WHERE project_id = ? AND digest = ? AND tombstoned = 0",
            (_project_id(project_id), self._digest(digest)),
        ).fetchone()
        if row is None:
            raise ArtifactNotFound("artifact was not found")
        return row

    def begin_upload(
        self,
        project_id: str,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
    ) -> str:
        project = _project_id(project_id)
        if not isinstance(content_type, str) or not content_type.strip():
            raise ValueError("content_type must be a non-empty string")
        if not isinstance(hold, bool):
            raise TypeError("hold must be a boolean")
        upload_id = "upload-" + uuid.uuid4().hex
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO uploads VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    upload_id,
                    project,
                    content_type.strip(),
                    json.dumps(_safe_metadata(metadata), sort_keys=True, separators=(",", ":")),
                    self._timestamp(retention_until) if _utc(retention_until) else None,
                    int(hold),
                    self._timestamp(self._now()),
                ),
            )
            self._record(connection, "upload_started", project, None, {"upload_id": upload_id})
            connection.commit()
        return upload_id

    def write(self, upload_id: str, chunk: bytes | bytearray | memoryview) -> None:
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError("upload content must be bytes-like")
        with self._connection() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM upload_chunks WHERE upload_id = ?",
                (upload_id,),
            ).fetchone()
            if connection.execute(
                "SELECT 1 FROM uploads WHERE upload_id = ?", (upload_id,)
            ).fetchone() is None:
                raise ArtifactStateError("upload is unknown or already finalized")
            connection.execute(
                "INSERT INTO upload_chunks(upload_id, ordinal, content) VALUES (?, ?, ?)",
                (upload_id, int(row[0]), bytes(chunk)),
            )
            connection.commit()

    def finalize(self, upload_id: str, *, expected_digest: str | None = None) -> ArtifactHandle:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            pending = connection.execute(
                "SELECT * FROM uploads WHERE upload_id = ?", (upload_id,)
            ).fetchone()
            if pending is None:
                raise ArtifactStateError("upload is unknown or already finalized")
            chunks = connection.execute(
                "SELECT content FROM upload_chunks WHERE upload_id = ? ORDER BY ordinal",
                (upload_id,),
            ).fetchall()
            content = b"".join(bytes(row[0]) for row in chunks)
            digest = hashlib.sha256(content).hexdigest()
            if expected_digest is not None and expected_digest != digest:
                self._record(
                    connection,
                    "finalize_rejected",
                    str(pending["project_id"]),
                    digest,
                    {"reason": "digest_mismatch"},
                )
                connection.commit()
                raise ArtifactIntegrityError("expected digest does not match content")
            project = str(pending["project_id"])
            existing = connection.execute(
                "SELECT * FROM objects WHERE project_id = ? AND digest = ?",
                (project, digest),
            ).fetchone()
            if existing is not None:
                if bool(existing["tombstoned"]):
                    raise ArtifactStateError("tombstoned digest cannot be reused")
                connection.execute("DELETE FROM uploads WHERE upload_id = ?", (upload_id,))
                self._record(connection, "finalize_idempotent", project, digest, {})
                connection.commit()
                return self._handle(existing)

            path = self._object_path(project, digest)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary: Path | None = None
            try:
                descriptor, raw = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
                temporary = Path(raw)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                if path.exists():
                    existing_bytes = path.read_bytes()
                    if hashlib.sha256(existing_bytes).hexdigest() != digest:
                        raise ArtifactIntegrityError("existing object bytes do not match digest")
                else:
                    os.replace(temporary, path)
                    temporary = None
                finalized_at = self._now()
                connection.execute(
                    "INSERT INTO objects VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
                    (
                        project,
                        digest,
                        len(content),
                        str(pending["content_type"]),
                        str(pending["metadata_json"]),
                        self._timestamp(finalized_at),
                        pending["retention_until"],
                        int(pending["hold"]),
                    ),
                )
                connection.execute("DELETE FROM uploads WHERE upload_id = ?", (upload_id,))
                self._record(connection, "finalized", project, digest, {"size": len(content)})
                connection.commit()
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink()
                    except FileNotFoundError:
                        pass
            return ArtifactHandle(
                project,
                digest,
                len(content),
                str(pending["content_type"]),
                json.loads(str(pending["metadata_json"])),
                finalized_at,
                self._parse_timestamp(pending["retention_until"]),
                bool(pending["hold"]),
            )

    def put(
        self,
        project_id: str,
        content: bytes | bytearray | memoryview,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
        expected_digest: str | None = None,
    ) -> ArtifactHandle:
        upload_id = self.begin_upload(
            project_id,
            content_type=content_type,
            metadata=metadata,
            retention_until=retention_until,
            hold=hold,
        )
        self.write(upload_id, content)
        return self.finalize(upload_id, expected_digest=expected_digest)

    def head(self, project_id: str, digest: str) -> ArtifactHandle:
        with self._connection() as connection:
            return self._handle(self._row(connection, project_id, digest))

    def get(self, project_id: str, digest: str) -> bytes:
        checked_digest = self._digest(digest)
        with self._connection() as connection:
            row = self._row(connection, project_id, checked_digest)
            handle = self._handle(row)
        path = self._object_path(project_id, checked_digest)
        try:
            content = path.read_bytes()
        except FileNotFoundError as error:
            raise ArtifactNotFound("artifact content is unavailable") from error
        if len(content) != handle.size or hashlib.sha256(content).hexdigest() != checked_digest:
            raise ArtifactIntegrityError("artifact content hash does not match its metadata")
        return content

    def set_hold(self, project_id: str, digest: str, hold: bool) -> ArtifactHandle:
        if not isinstance(hold, bool):
            raise TypeError("hold must be a boolean")
        with self._connection() as connection:
            row = self._row(connection, project_id, digest)
            connection.execute(
                "UPDATE objects SET hold = ? WHERE project_id = ? AND digest = ?",
                (int(hold), row["project_id"], row["digest"]),
            )
            self._record(connection, "hold_updated", str(row["project_id"]), str(row["digest"]), {"hold": hold})
            connection.commit()
            updated = connection.execute(
                "SELECT * FROM objects WHERE project_id = ? AND digest = ?",
                (row["project_id"], row["digest"]),
            ).fetchone()
            assert updated is not None
            return self._handle(updated)

    def _tombstone(self, project_id: str, digest: str, *, reason: str) -> ArtifactHandle:
        with self._connection() as connection:
            row = self._row(connection, project_id, digest)
            connection.execute(
                "UPDATE objects SET tombstoned = 1 WHERE project_id = ? AND digest = ?",
                (row["project_id"], row["digest"]),
            )
            self._record(connection, "tombstoned", str(row["project_id"]), str(row["digest"]), {"reason": reason})
            connection.commit()
            path = self._object_path(project_id, digest)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            updated = connection.execute(
                "SELECT * FROM objects WHERE project_id = ? AND digest = ?",
                (row["project_id"], row["digest"]),
            ).fetchone()
            assert updated is not None
            return self._handle(updated)

    def delete(self, project_id: str, digest: str) -> ArtifactHandle:
        handle = self.head(project_id, digest)
        now = self._now()
        if handle.hold:
            raise ArtifactRetentionError("legal hold prevents deletion")
        if handle.retention_until is not None and now < handle.retention_until:
            raise ArtifactRetentionError("retention period has not expired")
        return self._tombstone(project_id, digest, reason="explicit")

    def eligible_for_deletion(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]:
        current = _utc(now) if now is not None else self._now()
        assert current is not None
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM objects WHERE tombstoned = 0 AND hold = 0 "
                "AND retention_until IS NOT NULL AND retention_until <= ? ORDER BY project_id, digest",
                (self._timestamp(current),),
            ).fetchall()
            return tuple(self._handle(row) for row in rows)

    def purge_expired(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]:
        candidates = self.eligible_for_deletion(now=now)
        return tuple(
            self._tombstone(candidate.project_id, candidate.digest, reason="retention_expired")
            for candidate in candidates
        )

    def audit(self) -> tuple[ArtifactAudit, ...]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM audit ORDER BY audit_id").fetchall()
            return tuple(
                ArtifactAudit(
                    action=str(row["action"]),
                    project_id=str(row["project_id"]),
                    digest=row["digest"],
                    occurred_at=LocalObjectStorage._parse_timestamp(str(row["occurred_at"])),
                    details=json.loads(str(row["details_json"])),
                )
                for row in rows
            )

    def reconcile(self) -> dict[str, int]:
        """Remove only unreferenced pending files; never invent metadata.

        This bounded maintenance operation is safe after a process crash. It
        does not delete canonical objects and reports aggregate counts only.
        """
        removed = 0
        with self._connection() as connection:
            referenced = {
                str(row["digest"])
                for row in connection.execute("SELECT digest FROM objects WHERE tombstoned = 0")
            }
        for path in self._objects_root.glob("*/.pending-*"):
            try:
                path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
        return {"removed_pending": removed, "canonical_objects": len(referenced)}
