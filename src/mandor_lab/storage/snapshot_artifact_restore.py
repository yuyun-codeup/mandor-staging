"""Rehearse restoring one SQLite snapshot and its required artifact bytes, only on fixtures."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.artifacts.local import ArtifactRef, LocalArtifactStore
from mandor_lab.artifacts.rehearsal import FixtureManifestEntry, read_source_fixture
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.object_storage import ArtifactIntegrityError, ArtifactNotFound
from mandor_lab.observability import AuditLog, OutboxEvent, TransactionalOutbox
from mandor_lab.storage.backup import backup_database, restore_database, verify_database
from mandor_lab.storage.sqlite import SQLiteStore

_PROJECT = "fixture-project-1"
_NEIGHBOR = "fixture-project-2"
_CLOCK = datetime(2030, 1, 1, tzinfo=UTC)
_STAMP = "2030-01-01T00:00:00Z"
_FORMAT = "mandor.fixture-linked-restore.v1"
_MAX_ROWS = 8
_MAX_BYTES = 4_096
_HASH = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"fixture-artifact-[1-9][0-9]{0,5}")
_PROJECT_ID = re.compile(r"fixture-project-[1-9][0-9]{0,5}")
_REF_FIELDS = {"artifact_id", "project_id", "digest", "size_bytes", "media_type", "backend", "uri"}


class FixtureSnapshotError(ValueError):
    """A fixed, non-sensitive reason for rejecting part of the fixture bundle."""


@dataclass(frozen=True, slots=True)
class _Seal:
    """Origin-recorded checksums distinct from the package supplied for restore."""

    project_id: str
    sqlite_sha256: str
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class _Inputs:
    backup: Path
    manifest: bytes
    artifact_project: str
    artifacts: LocalArtifactStore


def _hash(value: bytes) -> str:
    return sha256(value).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode()


def _matching(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise FixtureSnapshotError("invalid_artifact_manifest")
    return result


def _manifest(raw: bytes, seal: _Seal) -> dict:
    if not isinstance(raw, bytes) or len(raw) > 16_384:
        raise FixtureSnapshotError("invalid_artifact_manifest")
    if _hash(raw) != seal.manifest_sha256:
        raise FixtureSnapshotError("artifact_manifest_fingerprint_mismatch")
    try:
        manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise FixtureSnapshotError("invalid_artifact_manifest") from None
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema", "project_id", "snapshot_sha256", "artifacts", "audit_sha256", "outbox_sha256",
    } or manifest["schema"] != _FORMAT:
        raise FixtureSnapshotError("invalid_artifact_manifest")
    if manifest["project_id"] != seal.project_id:
        raise FixtureSnapshotError("artifact_scope_mismatch")
    if manifest["snapshot_sha256"] != seal.sqlite_sha256:
        raise FixtureSnapshotError("artifact_manifest_snapshot_mismatch")
    if (
        not _matching(manifest["audit_sha256"], _HASH)
        or not _matching(manifest["outbox_sha256"], _HASH)
    ):
        raise FixtureSnapshotError("invalid_artifact_manifest")
    items = manifest["artifacts"]
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_ROWS:
        raise FixtureSnapshotError("required_artifact_manifest_empty_or_oversized")
    ids, hashes = set(), set()
    for item in items:
        if not isinstance(item, dict) or set(item) != _REF_FIELDS | {"mode"}:
            raise FixtureSnapshotError("invalid_artifact_manifest")
        if item["project_id"] != seal.project_id:
            raise FixtureSnapshotError("artifact_scope_mismatch")
        if item["mode"] != "content":
            raise FixtureSnapshotError("required_content_mode_missing")
        identifier, digest, size = item["artifact_id"], item["digest"], item["size_bytes"]
        if (
            not _matching(identifier, _ID) or identifier in ids
            or not _matching(digest, _HASH) or digest in hashes
            or type(size) is not int or not 1 <= size <= _MAX_BYTES
            or item["media_type"] != "text/plain"
            or item["backend"] != "local"
            or item["uri"] != f"artifact://sha256/{digest}"
        ):
            raise FixtureSnapshotError("invalid_artifact_manifest")
        ids.add(identifier)
        hashes.add(digest)
    return manifest


def _scoped_rows(connection: sqlite3.Connection, project_id: str) -> tuple[list, list, list]:
    refs = connection.execute(
        """SELECT artifact_id, project_id, digest, size_bytes, media_type, backend, uri
           FROM artifacts WHERE project_id = ? ORDER BY artifact_id LIMIT ?""",
        (project_id, _MAX_ROWS + 1),
    ).fetchall()
    audit = connection.execute(
        """SELECT audit_id, project_id, action, actor_id, occurred_at, payload_json
           FROM audit_records WHERE project_id = ? ORDER BY audit_id LIMIT ?""",
        (project_id, _MAX_ROWS + 1),
    ).fetchall()
    outbox = connection.execute(
        """SELECT event_id, project_id, event_type, payload_json, created_at, available_at,
                  published_at, attempts
           FROM outbox_events WHERE project_id = ? ORDER BY event_id LIMIT ?""",
        (project_id, _MAX_ROWS + 1),
    ).fetchall()
    return [dict(row) for row in refs], [dict(row) for row in audit], [dict(row) for row in outbox]


def _restored_rows(path: Path, seal: _Seal, manifest: dict) -> tuple[list, list, list]:
    # Reopen after restore_database has closed the destination, and never handle events.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        refs, audit, outbox = _scoped_rows(connection, seal.project_id)
        delivered = connection.execute(
            """SELECT EXISTS(
                   SELECT 1 FROM outbox_deliveries AS d JOIN outbox_events AS e USING (event_id)
                   WHERE e.project_id = ?
               )""",
            (seal.project_id,),
        ).fetchone()[0]
    expected = sorted(
        ({key: item[key] for key in _REF_FIELDS} for item in manifest["artifacts"]),
        key=lambda row: row["artifact_id"],
    )
    if refs != expected:
        raise FixtureSnapshotError("restored_artifact_reference_mismatch")
    if (
        len(audit) != len(refs)
        or _hash(_canonical(audit)) != manifest["audit_sha256"]
    ):
        raise FixtureSnapshotError("restored_audit_mismatch")
    if (
        len(outbox) != len(refs)
        or _hash(_canonical(outbox)) != manifest["outbox_sha256"]
        or delivered
        or any(event["published_at"] is not None or event["attempts"] != 0 for event in outbox)
    ):
        raise FixtureSnapshotError("restored_outbox_mismatch")
    required = {row["artifact_id"]: row["digest"] for row in refs}
    expected_links = sorted(required.items())
    for rows in (audit, outbox):
        links = []
        for row in rows:
            payload = json.loads(row["payload_json"], object_pairs_hook=_unique)
            if not isinstance(payload, dict) or set(payload) != {"artifact_id", "digest"}:
                raise FixtureSnapshotError("restored_event_link_mismatch")
            artifact_id = payload["artifact_id"]
            digest = payload["digest"]
            if not _matching(artifact_id, _ID) or required.get(artifact_id) != digest:
                raise FixtureSnapshotError("restored_event_link_mismatch")
            links.append((artifact_id, digest))
        if sorted(links) != expected_links:
            raise FixtureSnapshotError("restored_event_link_mismatch")
    return refs, audit, outbox


def _copy_and_verify(
    inputs: _Inputs, seal: _Seal, refs: list, artifact_directory: Path,
) -> int:
    target = LocalArtifactStore(artifact_directory)
    entries = []
    for row in refs:
        ref = ArtifactRef(
            row["digest"], row["size_bytes"], row["media_type"], "fixture", row["uri"],
        )
        entry = FixtureManifestEntry(seal.project_id, ref)
        try:
            payload = read_source_fixture(seal.project_id, inputs.artifacts, entry)
        except DomainError as error:
            reason = "required_artifact_missing" if error.code is ErrorCode.ARTIFACT_MISSING else (
                "required_artifact_invalid"
            )
            raise FixtureSnapshotError(reason) from None
        except (ArtifactIntegrityError, ArtifactNotFound, ValueError, KeyError, TypeError, OSError):
            raise FixtureSnapshotError("required_artifact_invalid") from None
        if target.put_bytes(payload, media_type=ref.media_type, classification="fixture") != ref:
            raise FixtureSnapshotError("restored_artifact_bytes_invalid")
        entries.append(entry)

    # Trust neither a write receipt nor a metadata-only check: read back actual bytes.
    restored = LocalArtifactStore(artifact_directory)
    try:
        return sum(
            len(read_source_fixture(seal.project_id, restored, entry)) for entry in entries
        )
    except (DomainError, ArtifactIntegrityError, ArtifactNotFound, ValueError, OSError):
        raise FixtureSnapshotError("restored_artifact_bytes_invalid") from None


def _restore(inputs: _Inputs, seal: _Seal) -> dict:
    if (
        not _matching(seal.project_id, _PROJECT_ID)
        or not _matching(seal.sqlite_sha256, _HASH)
        or not _matching(seal.manifest_sha256, _HASH)
    ):
        raise FixtureSnapshotError("invalid_origin_seal")
    if inputs.artifact_project != seal.project_id:
        raise FixtureSnapshotError("artifact_scope_mismatch")
    manifest = _manifest(inputs.manifest, seal)
    original = verify_database(inputs.backup)
    if original.sha256 != seal.sqlite_sha256:
        raise FixtureSnapshotError("sqlite_snapshot_fingerprint_mismatch")
    with TemporaryDirectory(prefix="mandor-linked-restore-") as directory:
        root = Path(directory)
        path = root / "restored.sqlite"
        prepared = restore_database(inputs.backup, path)
        checked = verify_database(path)
        if (
            checked.sha256 != prepared.sha256
            or checked.schema_version != original.schema_version
            or checked.table_counts != original.table_counts
        ):
            raise FixtureSnapshotError("restored_sqlite_integrity_mismatch")
        refs, audit, outbox = _restored_rows(path, seal, manifest)
        verified_bytes = _copy_and_verify(inputs, seal, refs, root / "artifacts")
        if _restored_rows(path, seal, manifest) != (refs, audit, outbox):
            raise FixtureSnapshotError("restored_evidence_changed")
    if verify_database(inputs.backup).sha256 != seal.sqlite_sha256:
        raise FixtureSnapshotError("sqlite_snapshot_fingerprint_mismatch")
    return {
        "required_artifacts_verified": len(refs),
        "required_bytes_verified": verified_bytes,
        "audit_records_verified": len(audit),
        "pending_outbox_verified": len(outbox),
    }


def _seed(
    source: SQLiteStore, project_id: str, identifiers: tuple[int, ...],
    artifacts: LocalArtifactStore,
) -> None:
    with source.transaction() as connection:
        for number in identifiers:
            # The neighbor has identical content for 1, but its binding and store are separate.
            identifier = f"fixture-artifact-{number if project_id == _PROJECT else 9}"
            body = f"disposable fixture bytes {number}\n".encode()
            ref = artifacts.put_bytes(body, media_type="text/plain", classification="fixture")
            connection.execute(
                """INSERT INTO artifacts
                       (artifact_id, project_id, digest, size_bytes, media_type,
                        backend, uri, created_at)
                   VALUES (?, ?, ?, ?, ?, 'local', ?, ?)""",
                (
                    identifier, project_id, ref.digest, ref.size_bytes, ref.media_type, ref.uri, _STAMP,
                ),
            )
            link = {"artifact_id": identifier, "digest": ref.digest}
            AuditLog().append(
                connection, audit_id=f"audit-{identifier}", project_id=project_id,
                actor_id="fixture-source", action="fixture.artifact_retained",
                payload=link, occurred_at=_CLOCK,
            )
            TransactionalOutbox().emit(
                connection,
                OutboxEvent(
                    f"event-{identifier}", project_id, "fixture.artifact_retained", link, _STAMP,
                ),
            )


@contextmanager
def _fixture(root: Path, *, label: str = "Synthetic source") -> Iterator[tuple[_Seal, _Inputs]]:
    artifacts = LocalArtifactStore(root / "bundle-artifacts")
    with SQLiteStore.open(":memory:") as source:
        source.create_project(_PROJECT, label)
        source.create_project(_NEIGHBOR, "Synthetic neighbor")
        _seed(source, _PROJECT, (1, 2), artifacts)
        _seed(source, _NEIGHBOR, (1,), LocalArtifactStore(root / "neighbor-artifacts"))
        with source.transaction() as connection:
            before = _scoped_rows(connection, _PROJECT)
            neighbor = _scoped_rows(connection, _NEIGHBOR)
        backup = root / "snapshot.sqlite"
        with source.transaction() as connection:
            snapshot_sha = backup_database(connection, backup).sha256
        refs, audit, outbox = before
        manifest = _canonical({
            "schema": _FORMAT,
            "project_id": _PROJECT,
            "snapshot_sha256": snapshot_sha,
            "artifacts": [dict(row, mode="content") for row in refs],
            "audit_sha256": _hash(_canonical(audit)),
            "outbox_sha256": _hash(_canonical(outbox)),
        })
        seal = _Seal(_PROJECT, snapshot_sha, _hash(manifest))
        try:
            yield seal, _Inputs(backup, manifest, _PROJECT, artifacts)
        finally:
            with source.transaction() as connection:
                if (
                    _scoped_rows(connection, _PROJECT) != before
                    or _scoped_rows(connection, _NEIGHBOR) != neighbor
                ):
                    raise FixtureSnapshotError("fixture_source_changed")


def rehearse() -> dict:
    """Run the fixed disposable fixture only; its result grants no operational permission."""
    try:
        with (
            TemporaryDirectory(prefix="mandor-linked-source-") as directory,
            _fixture(Path(directory)) as (seal, inputs),
        ):
            counts = _restore(inputs, seal)
    except FixtureSnapshotError as error:
        return {"status": "fail", "reason": str(error), "decision": "HOLD"}
    except (DomainError, OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return {"status": "fail", "reason": "fixture_snapshot_unavailable", "decision": "HOLD"}
    return {"status": "pass", "reason": None, "decision": "HOLD", "counts": counts}
