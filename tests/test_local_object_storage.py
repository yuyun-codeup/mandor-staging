"""Durable, provider-neutral object-storage contract tests."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from mandor.artifacts.local import LocalArtifactStore
from mandor.artifacts.rehearsal import FixtureManifestEntry, migrate_fixture, rehearse_restore
from mandor.object_storage import (
    ArtifactIntegrityError,
    ArtifactNotFound,
    ArtifactRetentionError,
    ArtifactStateError,
    LocalObjectStorage,
)


def test_local_store_survives_reopen_and_is_idempotent(tmp_path):
    root = tmp_path / "objects"
    first = LocalObjectStorage(root)
    handle = first.put(
        "project-a",
        b"durable bytes",
        content_type="text/plain",
        metadata={"token": "secret-value", "classification": "internal"},
    )
    assert handle.digest == hashlib.sha256(b"durable bytes").hexdigest()
    assert first.get("project-a", handle.digest) == b"durable bytes"
    assert first.audit()[-1].action == "finalized"

    reopened = LocalObjectStorage(root)
    assert reopened.head("project-a", handle.digest) == handle
    assert reopened.get("project-a", handle.digest) == b"durable bytes"
    replay = reopened.put("project-a", b"durable bytes", metadata={"different": True})
    assert replay == handle
    assert reopened.audit()[-1].action == "finalize_idempotent"
    assert reopened.head("project-a", handle.digest).metadata["token"] == "***REDACTED***"


def test_local_store_rejects_digest_mismatch_and_keeps_upload_for_retry(tmp_path):
    store = LocalObjectStorage(tmp_path)
    upload = store.begin_upload("project-a")
    store.write(upload, b"payload")
    with pytest.raises(ArtifactIntegrityError):
        store.finalize(upload, expected_digest="0" * 64)
    assert store.finalize(upload).digest == hashlib.sha256(b"payload").hexdigest()


def test_local_store_project_isolation_and_fail_closed_corruption(tmp_path):
    store = LocalObjectStorage(tmp_path)
    handle = store.put("project-a", b"scoped")
    with pytest.raises(ArtifactNotFound):
        store.get("project-b", handle.digest)
    path = tmp_path / "objects" / "project-a" / handle.digest
    path.write_bytes(b"tampered")
    with pytest.raises(ArtifactIntegrityError):
        store.get("project-a", handle.digest)
    assert store.head("project-a", handle.digest) == handle


def test_local_store_retention_hold_and_tombstone_survive_reopen(tmp_path):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    current = [now]
    store = LocalObjectStorage(tmp_path, clock=lambda: current[0])
    handle = store.put(
        "project-a",
        b"retained",
        retention_until=now + timedelta(days=1),
        hold=True,
    )
    with pytest.raises(ArtifactRetentionError):
        store.delete("project-a", handle.digest)
    assert store.eligible_for_deletion() == ()
    store.set_hold("project-a", handle.digest, False)
    current[0] += timedelta(days=1)
    assert store.eligible_for_deletion()[0].digest == handle.digest
    deleted = store.purge_expired()
    assert deleted[0].tombstoned
    reopened = LocalObjectStorage(tmp_path, clock=lambda: current[0])
    with pytest.raises(ArtifactNotFound):
        reopened.get("project-a", handle.digest)
    with pytest.raises(ArtifactStateError):
        reopened.put("project-a", b"retained")


def test_local_store_partial_upload_is_not_visible_and_reconcile_is_safe(tmp_path):
    store = LocalObjectStorage(tmp_path)
    upload = store.begin_upload("project-a")
    store.write(upload, b"partial")
    digest = hashlib.sha256(b"partial").hexdigest()
    with pytest.raises(ArtifactNotFound):
        store.head("project-a", digest)
    assert store.reconcile()["canonical_objects"] == 0
    # A second process can finish the durable upload because chunks are stored
    # in SQLite, not in an in-memory worker object.
    reopened = LocalObjectStorage(tmp_path)
    assert reopened.finalize(upload).digest == digest


def test_existing_fixture_migration_accepts_durable_object_store(tmp_path):
    source = LocalArtifactStore(tmp_path / "source")
    payload = b"fixture artifact"
    ref = source.put_bytes(payload, media_type="text/plain", classification="fixture")
    entry = FixtureManifestEntry("fixture-project-1", ref)
    target = LocalObjectStorage(tmp_path / "target")
    migrate_fixture(entry.project_id, source, target, entry)
    assert rehearse_restore(entry.project_id, target, entry) == entry
    assert LocalObjectStorage(tmp_path / "target").get(entry.project_id, ref.digest) == payload

