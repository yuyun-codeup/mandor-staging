"""SQLite backup, restore, and integrity evidence helpers.

The helpers operate on an already-open connection and local paths. They do not
publish, contact providers, or resolve credentials.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mandor_lab.domain.errors import DomainError, ErrorCode


@dataclass(frozen=True)
class BackupManifest:
    """Safe, reproducible evidence for one SQLite backup."""

    path: str
    sha256: str
    schema_version: int
    integrity_check: str
    created_at: str
    table_counts: tuple[tuple[str, int], ...]


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inspect(connection: sqlite3.Connection) -> tuple[int, str, tuple[tuple[str, int], ...]]:
    result = connection.execute("PRAGMA integrity_check").fetchone()
    integrity = str(result[0]) if result else "unknown"
    if integrity != "ok":
        raise DomainError(
            ErrorCode.CONFLICT,
            "SQLite integrity check failed",
            details={"integrity_check": integrity},
        )
    row = connection.execute(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
    ).fetchone()
    schema_version = int(row[0]) if row else 0
    table_rows = connection.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """
    ).fetchall()
    counts = tuple(
        (
            str(table[0]),
            int(
                connection.execute(
                    f"SELECT COUNT(*) FROM [{str(table[0]).replace(']', ']]')}]"
                ).fetchone()[0]
            ),
        )
        for table in table_rows
    )
    return schema_version, integrity, counts


def backup_database(
    source: sqlite3.Connection,
    destination: str | Path,
) -> BackupManifest:
    """Create an atomic SQLite backup and return non-sensitive evidence."""

    target_path = Path(destination)
    if target_path.exists():
        raise DomainError(
            ErrorCode.CONFLICT,
            "Backup destination already exists",
            details={"path": str(target_path)},
        )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        descriptor, raw_path = tempfile.mkstemp(
            prefix=".mandor-backup-",
            suffix=".db",
            dir=target_path.parent,
        )
        os.close(descriptor)
        temporary_path = Path(raw_path)
        target = sqlite3.connect(str(temporary_path))
        try:
            source.backup(target)
            target.commit()
            schema_version, integrity, counts = _inspect(target)
        finally:
            target.close()
        os.replace(temporary_path, target_path)
        temporary_path = None
        return BackupManifest(
            path=str(target_path),
            sha256=_sha256(target_path),
            schema_version=schema_version,
            integrity_check=integrity,
            created_at=_timestamp(),
            table_counts=counts,
        )
    except sqlite3.DatabaseError as exc:
        raise DomainError(
            ErrorCode.CONFLICT,
            "SQLite backup failed",
            details={"path": str(target_path)},
        ) from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass


def verify_database(path: str | Path) -> BackupManifest:
    """Verify a backup without mutating it."""

    database_path = Path(path)
    if not database_path.is_file():
        raise DomainError(
            ErrorCode.NOT_FOUND,
            "SQLite backup was not found",
            details={"path": str(database_path)},
        )
    try:
        connection = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
        try:
            schema_version, integrity, counts = _inspect(connection)
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        raise DomainError(
            ErrorCode.CONFLICT,
            "SQLite backup is not readable",
            details={"path": str(database_path)},
        ) from exc
    return BackupManifest(
        path=str(database_path),
        sha256=_sha256(database_path),
        schema_version=schema_version,
        integrity_check=integrity,
        created_at=_timestamp(),
        table_counts=counts,
    )


def restore_database(
    source: str | Path,
    destination: str | Path,
) -> BackupManifest:
    """Restore an isolated database from a verified backup.

    The destination must not exist. Operators can inspect the restored copy
    before replacing a live database, keeping rollback non-destructive.
    """

    source_path = Path(source)
    destination_path = Path(destination)
    if source_path.resolve() == destination_path.resolve():
        raise DomainError(
            ErrorCode.CONFLICT,
            "Restore source and destination must differ",
        )
    verify_database(source_path)
    if destination_path.exists():
        raise DomainError(
            ErrorCode.CONFLICT,
            "Restore destination already exists",
            details={"path": str(destination_path)},
        )
    source_connection = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    try:
        return backup_database(source_connection, destination_path)
    finally:
        source_connection.close()
