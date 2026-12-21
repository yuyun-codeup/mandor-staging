"""Verify full synthetic batch migration, restore, retry and safe failure results."""

import json
import subprocess
import sys

import pytest

from mandor_lab.artifacts.batch_rehearsal import BatchManifestError, migrate_batch, restore_batch
from mandor_lab.artifacts.local import LocalArtifactStore
from mandor_lab.object_storage import ArtifactNotFound, FakeObjectStorage

PROJECT = "fixture-project-1"
OTHER = "fixture-project-2"


def _ref(source, body):
    return source.put_bytes(
        body, media_type="text/plain", classification="fixture",
        producer_attempt_id="fixture-attempt-1",
    )


def _row(ref, *, mode="content"):
    return {
        "digest": ref.digest,
        "size_bytes": ref.size_bytes,
        "classification": ref.classification,
        "media_type": ref.media_type,
        "producer_attempt_id": ref.producer_attempt_id,
        "mode": mode,
    }


def _manifest(*rows, project=PROJECT, version=1):
    return json.dumps({
        "schema": "mandor.fixture-artifact-batch",
        "schema_version": version,
        "project_id": project,
        "items": rows,
    }).encode()


def _counts(report, **expected):
    assert report["counts"] == {
        k: expected.get(k, 0) for k in ("copied", "reused", "restored", "metadata_only", "failed")
    }
    assert report["evidence_class"] == "synthetic-only"
    assert report["cross_object_atomic"] is False


def test_cli_uses_installed_entry_point_without_paths():
    cmd = [sys.executable, "-m", "mandor_lab.artifacts.batch_rehearsal"]
    result = subprocess.run(cmd, capture_output=True, check=False, timeout=10)
    assert result.returncode == 0
    assert not result.stderr
    reports = json.loads(result.stdout)
    for stage, expected in [("migration", "copied"), ("retry", "reused"), ("restore", "restored")]:
        assert reports[stage]["status"] == "complete"
        _counts(reports[stage], **{expected: 2})
    assert b"fixture-project" not in result.stdout
    assert b"fixture bundle item" not in result.stdout
    rejected = subprocess.run(
        [*cmd, "/tmp/private-operator-note"], capture_output=True, check=False, timeout=10
    )
    assert rejected.returncode == 2
    assert json.loads(rejected.stdout) == {"status": "invalid_arguments"}
    assert not rejected.stderr


def test_empty_and_invalid_manifest_leave_storage_unchanged(tmp_path):
    source = LocalArtifactStore(tmp_path)
    ref = _ref(source, b"source fixture")
    fake = FakeObjectStorage()
    for report in [
        migrate_batch(PROJECT, source, fake, _manifest()),
        restore_batch(PROJECT, fake, _manifest()),
    ]:
        assert report["status"] == "empty"
        _counts(report)
        assert report["items"] == []

    row = _row(ref)
    for raw, reason in [
        (_manifest(row, project=OTHER), "project_scope_mismatch"),
        (_manifest(row, version=True), "unsupported_manifest"),
        (_manifest(row, row), "duplicate_artifact"),
        (_manifest(row, dict(row, digest="../private")), "invalid_manifest_item"),
        (_manifest(row, dict(row, actor="private-operator-note")), "invalid_manifest_item"),
        (_manifest(row, dict(row, size_bytes=262_145)), "invalid_manifest_item"),
        (_manifest(*[dict(row, digest=f"{i:064x}", size_bytes=262_144) for i in range(9)]),
         "batch_size_exceeded"),
        (_manifest(*[row] * 33), "invalid_item_count"),
        (b" " * 16_385, "invalid_manifest_size"),
        (b'{"items": [], "items": []}', "duplicate_manifest_field"),
        (b"{", "invalid_manifest_json"),
    ]:
        with pytest.raises(BatchManifestError, match=f"^{reason}$"):
            migrate_batch(PROJECT, source, fake, raw)
        with pytest.raises(BatchManifestError, match=f"^{reason}$"):
            restore_batch(PROJECT, fake, raw)
    assert not fake.audit()
    assert source.get_bytes(ref) == b"source fixture"


def test_partial_upload_and_retry_do_not_duplicate_or_delete_source(tmp_path):
    class InterruptingFake(FakeObjectStorage):
        def write(self, upload_id, chunk):
            if chunk == b"interrupted" and self.interrupt:
                self.interrupt = False
                super().write(upload_id, chunk[:1])
                raise OSError("private-transport-diagnostic")
            super().write(upload_id, chunk)

    source = LocalArtifactStore(tmp_path)
    full = _ref(source, b"success")
    interrupted = _ref(source, b"interrupted")
    fake = InterruptingFake()
    fake.interrupt = True
    raw = _manifest(_row(full), _row(interrupted))

    initial = migrate_batch(PROJECT, source, fake, raw)
    assert initial["status"] == "partial"
    _counts(initial, copied=1, failed=1)
    assert initial["items"][1] == {
        "ordinal": 2, "status": "failed", "reason": "storage_unavailable",
    }
    with pytest.raises(ArtifactNotFound):
        fake.get(PROJECT, interrupted.digest)
    first_restore = restore_batch(PROJECT, fake, raw)
    assert first_restore["status"] == "partial"
    assert first_restore["items"][1]["reason"] == "object_unavailable"
    _counts(first_restore, restored=1, failed=1)

    retry = migrate_batch(PROJECT, source, fake, raw)
    assert retry["status"] == "complete"
    _counts(retry, reused=1, copied=1)
    _counts(migrate_batch(PROJECT, source, fake, raw), reused=2)
    _counts(restore_batch(PROJECT, fake, raw), restored=2)
    assert sum(event.action == "finalized" for event in fake.audit()) == 2
    assert source.get_bytes(full) == b"success"
    assert source.get_bytes(interrupted) == b"interrupted"
    assert "private-transport-diagnostic" not in str(initial)


def test_missing_and_corrupt_local_content_does_not_become_canonical(tmp_path):
    source = LocalArtifactStore(tmp_path)
    fake = FakeObjectStorage()
    good = _ref(source, b"good")
    corrupt = _ref(source, b"corrupt")
    missing = _ref(source, b"missing")
    corrupt_path = tmp_path / corrupt.digest[:2] / corrupt.digest
    missing_path = tmp_path / missing.digest[:2] / missing.digest
    corrupt_path.write_bytes(b"wrong-body")
    missing_path.unlink()
    report = migrate_batch(PROJECT, source, fake, _manifest(*map(_row, (good, corrupt, missing))))
    _counts(report, copied=1, failed=2)
    assert [item["reason"] for item in report["items"]] == [
        None, "integrity_mismatch", "source_unavailable",
    ]
    for ref in (corrupt, missing):
        with pytest.raises(ArtifactNotFound):
            fake.head(PROJECT, ref.digest)
    assert source.get_bytes(good) == b"good"
    assert corrupt_path.read_bytes() == b"wrong-body"
    assert not missing_path.exists()


def test_metadata_only_distinguishes_metadata_from_available_content(tmp_path):
    class MetadataFake(FakeObjectStorage):
        reads = 0

        def get(self, project_id, digest):
            self.reads += 1
            raise ArtifactNotFound("blob temporarily unavailable")

    source = LocalArtifactStore(tmp_path)
    payload = b"metadata fixture"
    ref = _ref(source, payload)
    path = tmp_path / ref.digest[:2] / ref.digest
    path.unlink()
    fake = MetadataFake()
    metadata = _manifest(_row(ref, mode="metadata-only"))
    _counts(migrate_batch(PROJECT, source, fake, metadata), metadata_only=1)
    assert not fake.audit()
    fake.put(
        PROJECT, payload, content_type=ref.media_type,
        metadata={
            "classification": ref.classification, "producer_attempt_id": ref.producer_attempt_id,
        },
    )
    _counts(restore_batch(PROJECT, fake, metadata), metadata_only=1)
    assert fake.reads == 0
    checked = restore_batch(PROJECT, fake, _manifest(_row(ref)))
    assert checked["status"] == "failed"
    assert checked["items"][0]["reason"] == "object_unavailable"
    assert fake.reads == 1


def test_held_object_is_untouched_and_tombstone_cannot_be_overwritten(tmp_path):
    source = LocalArtifactStore(tmp_path)
    fake = FakeObjectStorage()
    held = _ref(source, b"held")
    deleted = _ref(source, b"tombstoned")
    for ref, hold in [(held, True), (deleted, False)]:
        fake.put(
            PROJECT, source.get_bytes(ref), content_type=ref.media_type, hold=hold,
            metadata={
            "classification": ref.classification, "producer_attempt_id": ref.producer_attempt_id,
        },
        )
    first_handle = fake.head(PROJECT, held.digest)
    fake.delete(PROJECT, deleted.digest)
    raw = _manifest(_row(held), _row(deleted))
    migration = migrate_batch(PROJECT, source, fake, raw)
    assert migration["status"] == "partial"
    _counts(migration, reused=1, failed=1)
    assert migration["items"][1]["reason"] == "object_state_conflict"
    restore = restore_batch(PROJECT, fake, raw)
    _counts(restore, restored=1, failed=1)
    assert restore["items"][1]["reason"] == "object_unavailable"
    assert fake.head(PROJECT, held.digest) == first_handle
    assert first_handle.hold
    for ref in (held, deleted):
        assert ref.digest not in str(migration)
        assert source.get_metadata(ref) == ref
    with pytest.raises(ArtifactNotFound):
        fake.get(PROJECT, deleted.digest)


def test_wrong_project_and_corrupt_recorded_read_are_not_restored(tmp_path):
    class ShortReadFake(FakeObjectStorage):
        def get(self, project_id, digest):
            return super().get(project_id, digest)[:-1]

    source = LocalArtifactStore(tmp_path)
    ref = _ref(source, b"recorded")
    fake = ShortReadFake()
    fake.put(
        OTHER, b"recorded", content_type=ref.media_type,
        metadata={
            "classification": ref.classification, "producer_attempt_id": ref.producer_attempt_id,
        },
    )
    not_found = restore_batch(PROJECT, fake, _manifest(_row(ref)))
    assert not_found["items"][0]["reason"] == "object_unavailable"
    bad = restore_batch(OTHER, fake, _manifest(_row(ref), project=OTHER))
    assert bad["items"][0]["reason"] == "integrity_mismatch"
    assert ref.digest not in str(bad)
