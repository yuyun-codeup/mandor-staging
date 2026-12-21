from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mandor_lab.artifacts import LocalArtifactStore
from mandor_lab.artifacts.rehearsal import FixtureManifestEntry, migrate_fixture, rehearse_restore
from mandor_lab.object_storage import ArtifactIntegrityError, ArtifactNotFound, FakeObjectStorage


@pytest.fixture
def fixture_source(tmp_path):
    source = LocalArtifactStore(tmp_path / "source")
    payload = b"synthetic status report\n"
    ref = source.put_bytes(
        payload,
        media_type="text/plain",
        classification="fixture",
        producer_attempt_id="attempt-demo",
    )
    return source, FixtureManifestEntry("project-a", ref), payload


def test_roundtrip_preserves_reference_and_source(fixture_source):
    source, entry, payload = fixture_source
    fake = FakeObjectStorage()

    migrate_fixture("project-a", source, fake, entry)
    assert fake.get("project-a", entry.artifact.digest) == payload
    for _ in range(2):
        assert rehearse_restore("project-a", fake, entry) == entry

    assert source.get_bytes(entry.artifact) == payload
    assert source.get_metadata(entry.artifact) == entry.artifact
    assert sum(event.action == "finalized" for event in fake.audit()) == 1


def test_scope_is_not_inferred_from_digest(fixture_source):
    source, entry, _ = fixture_source
    fake = FakeObjectStorage()
    with pytest.raises(ArtifactNotFound):
        migrate_fixture("project-b", source, fake, entry)
    assert not fake.audit()
    migrate_fixture("project-a", source, fake, entry)
    with pytest.raises(ArtifactNotFound):
        rehearse_restore("project-b", fake, entry)
    with pytest.raises(ArtifactNotFound):
        rehearse_restore("project-b", fake, replace(entry, project_id="project-b"))


def test_pending_and_missing_content_cannot_be_restored(fixture_source):
    source, entry, payload = fixture_source
    fake = FakeObjectStorage()
    with pytest.raises(ArtifactNotFound):
        rehearse_restore("project-a", fake, entry)

    upload = fake.begin_upload("project-a")
    fake.write(upload, payload[:3])
    with pytest.raises(ArtifactIntegrityError):
        fake.finalize(upload, expected_digest=entry.artifact.digest)
    with pytest.raises(ArtifactNotFound):
        rehearse_restore("project-a", fake, entry)

    assert source.get_bytes(entry.artifact) == payload
    assert source.get_metadata(entry.artifact) == entry.artifact


def test_wrong_manifest_fails_before_copy(fixture_source):
    source, entry, payload = fixture_source
    fake = FakeObjectStorage()
    wrong = replace(entry, artifact=replace(entry.artifact, size_bytes=len(payload) + 1))
    with pytest.raises(ArtifactIntegrityError):
        migrate_fixture("project-a", source, fake, wrong)
    assert not fake.audit()
    assert source.get_metadata(entry.artifact) == entry.artifact


def test_restore_verifies_metadata_and_actual_payload(fixture_source):
    source, entry, payload = fixture_source

    class ShortReadFake(FakeObjectStorage):
        def get(self, project_id: str, digest: str) -> bytes:
            return super().get(project_id, digest)[:-1]

    fake = ShortReadFake()
    migrate_fixture("project-a", source, fake, entry)
    wrong = replace(entry, artifact=replace(entry.artifact, producer_attempt_id="other"))
    with pytest.raises(ArtifactIntegrityError, match="manifest"):
        rehearse_restore("project-a", fake, wrong)
    with pytest.raises(ArtifactIntegrityError, match="content"):
        rehearse_restore("project-a", fake, entry)
    assert source.get_bytes(entry.artifact) == payload


def test_restore_respects_project_specific_hold_and_tombstone(fixture_source):
    source, held, payload = fixture_source
    peer = replace(held, project_id="project-b")
    now = datetime(2026, 1, 1, tzinfo=UTC)
    expires = now + timedelta(days=1)
    fake = FakeObjectStorage(clock=lambda: now)
    ref = held.artifact
    for entry in (held, peer):
        fake.put(
            entry.project_id,
            payload,
            expected_digest=ref.digest,
            content_type=ref.media_type,
            metadata={
                "classification": ref.classification,
                "producer_attempt_id": ref.producer_attempt_id,
            },
            retention_until=expires,
            hold=entry == held,
        )
        assert rehearse_restore(entry.project_id, fake, entry) == entry

    now = expires
    purged = fake.purge_expired()
    assert [(handle.project_id, handle.digest) for handle in purged] == [
        (peer.project_id, ref.digest)
    ]
    with pytest.raises(ArtifactNotFound):
        rehearse_restore(peer.project_id, fake, peer)
    assert rehearse_restore(held.project_id, fake, held) == held
    retained = fake.head(held.project_id, ref.digest)
    assert retained.hold and retained.retention_until == expires

    fake.set_hold(held.project_id, ref.digest, False)
    assert [handle.project_id for handle in fake.purge_expired()] == [held.project_id]
    with pytest.raises(ArtifactNotFound):
        rehearse_restore(held.project_id, fake, held)
    assert source.get_bytes(ref) == payload
    assert source.get_metadata(ref) == ref
