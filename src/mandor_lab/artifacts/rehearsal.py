"""Single-artifact migration and disposable restore drills for synthetic fixtures only."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from tempfile import TemporaryDirectory

from mandor_lab.artifacts.local import ArtifactRef, LocalArtifactStore
from mandor_lab.object_storage import ArtifactIntegrityError, ArtifactNotFound, FakeObjectStorage


@dataclass(frozen=True)
class FixtureManifestEntry:
    """A trusted fixture manifest declares the source project's expected artifact reference."""

    project_id: str
    artifact: ArtifactRef

    def __post_init__(self) -> None:
        if not self.project_id or self.project_id.strip() != self.project_id:
            raise ValueError("project_id must be nonempty and canonical")


def _verify_payload(ref: ArtifactRef, payload: bytes) -> None:
    if ref.size_bytes != len(payload) or ref.digest != sha256(payload).hexdigest():
        raise ArtifactIntegrityError("fixture content differs from its manifest")


def _metadata(ref: ArtifactRef) -> dict[str, str | None]:
    return {"classification": ref.classification, "producer_attempt_id": ref.producer_attempt_id}


def migrate_fixture(
    project_id: str,
    source: LocalArtifactStore,
    target: FakeObjectStorage,
    entry: FixtureManifestEntry,
) -> None:
    """Copy one verified reference from its project-specific local fixture store."""
    if project_id != entry.project_id:
        raise ArtifactNotFound("artifact was not found")
    ref = entry.artifact
    if source.get_metadata(ref) != ref:
        raise ArtifactIntegrityError("fixture reference differs from the local manifest")
    payload = source.get_bytes(ref)
    _verify_payload(ref, payload)
    handle = target.put(
        project_id,
        payload,
        expected_digest=ref.digest,
        content_type=ref.media_type,
        metadata=_metadata(ref),
    )
    if handle.content_type != ref.media_type or handle.metadata != _metadata(ref):
        raise ArtifactIntegrityError("existing fake object has different fixture metadata")


def rehearse_restore(
    project_id: str, source: FakeObjectStorage, entry: FixtureManifestEntry
) -> FixtureManifestEntry:
    """Restore a finalized blob and its reference into a new, disposable local store."""
    if project_id != entry.project_id:
        raise ArtifactNotFound("artifact was not found")
    ref = entry.artifact
    handle = source.head(project_id, ref.digest)
    if (
        handle.project_id != project_id
        or handle.digest != ref.digest
        or handle.size != ref.size_bytes
        or handle.content_type != ref.media_type
        or handle.metadata != _metadata(ref)
        or ref.uri != f"artifact://sha256/{ref.digest}"
    ):
        raise ArtifactIntegrityError("fake object differs from the restore manifest")
    payload = source.get(project_id, ref.digest)
    _verify_payload(ref, payload)

    with TemporaryDirectory(prefix="mandor-artifact-fixture-") as directory:
        restored = LocalArtifactStore(directory)
        receipt = restored.put_bytes(
            payload,
            media_type=handle.content_type,
            classification=ref.classification,
            producer_attempt_id=ref.producer_attempt_id,
        )
        if receipt != ref or restored.get_metadata(receipt) != ref:
            raise ArtifactIntegrityError("restored artifact reference differs from its manifest")
        _verify_payload(ref, restored.get_bytes(receipt))
    return FixtureManifestEntry(project_id, receipt)
