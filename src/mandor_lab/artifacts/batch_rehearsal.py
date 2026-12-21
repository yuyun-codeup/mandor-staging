"""Bounded, project-scoped batch rehearsal using disposable artifact fixtures only."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from tempfile import TemporaryDirectory

from mandor_lab.artifacts.local import ArtifactRef, LocalArtifactStore
from mandor_lab.artifacts.rehearsal import (
    FixtureManifestEntry,
    migrate_fixture,
    read_object_fixture,
    read_source_fixture,
    rehearse_restore,
    verify_object_fixture_metadata,
    verify_source_fixture_metadata,
)
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.object_storage import (
    ArtifactIntegrityError,
    ArtifactNotFound,
    ArtifactStateError,
    ArtifactStoreError,
    FakeObjectStorage,
)

_SCHEMA = "mandor.fixture-artifact-batch"
_MAX_MANIFEST = 16_384
_MAX_ITEMS = 32
_MAX_ITEM_BYTES = 256 * 1024
_MAX_BATCH_BYTES = 2 * 1024 * 1024
_FIELDS = {"digest", "size_bytes", "media_type", "classification", "producer_attempt_id", "mode"}
_PROJECT = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,39}")
_ATTEMPT = re.compile(r"fixture-attempt-[a-z0-9][a-z0-9-]{0,31}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MIME = re.compile(r"[a-z][a-z0-9.+-]{0,30}/[a-z0-9][a-z0-9.+-]{0,62}")


class BatchManifestError(ValueError):
    """The manifest is not safe or does not bind to the requested fixture project."""


@dataclass(frozen=True)
class _Item:
    entry: FixtureManifestEntry
    metadata_only: bool


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    parsed = dict(pairs)
    if len(parsed) != len(pairs):
        raise BatchManifestError("duplicate_manifest_field")
    return parsed


def _matches(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _parse(raw: bytes, project: str) -> tuple[_Item, ...]:
    if not _matches(project, _PROJECT):
        raise BatchManifestError("invalid_project_scope")
    if not isinstance(raw, bytes) or len(raw) > _MAX_MANIFEST:
        raise BatchManifestError("invalid_manifest_size")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except BatchManifestError:
        raise
    except (ValueError, RecursionError):
        raise BatchManifestError("invalid_manifest_json") from None
    fields = {"schema", "schema_version", "project_id", "items"}
    if not isinstance(data, dict) or set(data) != fields:
        raise BatchManifestError("invalid_manifest")
    if (
        data["schema"] != _SCHEMA
        or type(data["schema_version"]) is not int
        or data["schema_version"] != 1
    ):
        raise BatchManifestError("unsupported_manifest")
    if data["project_id"] != project:
        raise BatchManifestError("project_scope_mismatch")
    rows = data["items"]
    if not isinstance(rows, list) or len(rows) > _MAX_ITEMS:
        raise BatchManifestError("invalid_item_count")

    output = []
    seen = set()
    total_bytes = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != _FIELDS:
            raise BatchManifestError("invalid_manifest_item")
        digest, size, mode = row["digest"], row["size_bytes"], row["mode"]
        media_type, classification = row["media_type"], row["classification"]
        attempt = row["producer_attempt_id"]
        if (
            not _matches(digest, _DIGEST)
            or type(size) is not int
            or not 0 <= size <= _MAX_ITEM_BYTES
            or mode not in ("content", "metadata-only")
            or not _matches(media_type, _MIME)
            or classification not in ("fixture", "internal", "public", "restricted")
            or (attempt is not None and not _matches(attempt, _ATTEMPT))
        ):
            raise BatchManifestError("invalid_manifest_item")
        if digest in seen:
            raise BatchManifestError("duplicate_artifact")
        seen.add(digest)
        if mode == "content":
            total_bytes += size
            if total_bytes > _MAX_BATCH_BYTES:
                raise BatchManifestError("batch_size_exceeded")
        ref = ArtifactRef(
            digest=digest,
            size_bytes=size,
            media_type=media_type,
            classification=classification,
            uri=f"artifact://sha256/{digest}",
            producer_attempt_id=attempt,
        )
        output.append(_Item(FixtureManifestEntry(project, ref), mode == "metadata-only"))
    return tuple(output)


def _run_batch(
    operation: str,
    items: tuple[_Item, ...],
    perform: Callable[[_Item], str],
) -> dict:
    rows = []
    for ordinal, item in enumerate(items, start=1):
        reason = None
        status = "failed"
        try:
            status = perform(item)
        except ArtifactNotFound:
            reason = "object_unavailable"
        except ArtifactStateError:
            reason = "object_state_conflict"
        except (ArtifactIntegrityError, ValueError, TypeError, KeyError):
            reason = "integrity_mismatch"
        except DomainError as exc:
            reason = (
                "source_unavailable" if exc.code == ErrorCode.ARTIFACT_MISSING
                else "integrity_mismatch"
            )
        except (ArtifactStoreError, OSError):
            reason = "storage_unavailable"
        rows.append({"ordinal": ordinal, "status": status, "reason": reason})
    counts = Counter(row["status"] for row in rows)
    failed = counts["failed"]
    if not rows:
        status = "empty"
    elif failed:
        status = "failed" if failed == len(rows) else "partial"
    else:
        status = "complete"
    return {
        "schema_version": 1,
        "evidence_class": "synthetic-only",
        "operation": operation,
        "status": status,
        "cross_object_atomic": False,
        "counts": {
            key: counts[key] for key in ("copied", "reused", "restored", "metadata_only", "failed")
        },
        "items": rows,
    }


def migrate_batch(
    project: str, source: LocalArtifactStore, target: FakeObjectStorage, manifest: bytes
) -> dict:
    """Validate the entire manifest, then copy each entry without deleting source."""
    items = _parse(manifest, project)

    def migrate(item: _Item) -> str:
        entry = item.entry
        if item.metadata_only:
            verify_source_fixture_metadata(project, source, entry)
            return "metadata_only"
        try:
            verify_object_fixture_metadata(project, target, entry)
        except ArtifactNotFound:
            migrate_fixture(project, source, target, entry)
            read_object_fixture(project, target, entry)
            return "copied"
        read_source_fixture(project, source, entry)
        read_object_fixture(project, target, entry)
        return "reused"

    return _run_batch("migrate", items, migrate)


def restore_batch(project: str, source: FakeObjectStorage, manifest: bytes) -> dict:
    """Check or restore each entry into fresh local temporary storage, never into the source."""
    items = _parse(manifest, project)

    def restore(item: _Item) -> str:
        if item.metadata_only:
            verify_object_fixture_metadata(project, source, item.entry)
            return "metadata_only"
        rehearse_restore(project, source, item.entry)
        return "restored"

    return _run_batch("restore", items, restore)


def main() -> int:
    """Use hard-coded synthetic fixtures; accept no files, destinations or accounts."""
    if sys.argv[1:]:
        print('{"status": "invalid_arguments"}')
        return 2
    project = "fixture-project-1"
    target = FakeObjectStorage()
    with TemporaryDirectory(prefix="mandor-batch-source-") as directory:
        source = LocalArtifactStore(directory)
        refs = [
            source.put_bytes(
                payload, media_type="text/plain", classification="fixture",
                producer_attempt_id="fixture-attempt-1",
            )
            for payload in (b"fixture bundle item one", b"fixture bundle item two")
        ]
        manifest = json.dumps({
            "schema": _SCHEMA, "schema_version": 1, "project_id": project,
            "items": [
                {
                    "digest": ref.digest, "size_bytes": ref.size_bytes,
                    "classification": ref.classification, "media_type": ref.media_type,
                    "producer_attempt_id": ref.producer_attempt_id, "mode": "content",
                }
                for ref in refs
            ],
        }).encode()
        migration = migrate_batch(project, source, target, manifest)
        retry = migrate_batch(project, source, target, manifest)
        restore = restore_batch(project, target, manifest)
    result = {"migration": migration, "retry": retry, "restore": restore}
    print(json.dumps(result, sort_keys=True))
    return 0 if all(report["status"] == "complete" for report in result.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
