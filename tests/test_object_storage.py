from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mandor_lab.object_storage import (
    ArtifactIntegrityError,
    ArtifactNotFound,
    ArtifactRetentionError,
    FakeObjectStorage,
)


def test_partial_upload_is_not_canonical_until_finalize() -> None:
    store = FakeObjectStorage()
    upload = store.begin_upload("project-a")
    store.write(upload, b"partial")

    with pytest.raises(ArtifactNotFound):
        store.head("project-a", "a" * 64)

    handle = store.finalize(upload)
    assert handle.size == len(b"partial")
    assert store.get("project-a", handle.digest) == b"partial"


def test_digest_mismatch_rejects_and_keeps_upload_for_retry() -> None:
    store = FakeObjectStorage()
    upload = store.begin_upload("project-a")
    store.write(upload, b"payload")

    with pytest.raises(ArtifactIntegrityError):
        store.finalize(upload, expected_digest="0" * 64)

    handle = store.finalize(upload)
    assert store.get("project-a", handle.digest) == b"payload"


def test_project_scope_and_idempotent_put_are_enforced() -> None:
    store = FakeObjectStorage()
    first = store.put("project-a", b"same", metadata={"owner": "team"})
    second = store.put("project-a", b"same", metadata={"owner": "different"})

    assert second == first
    with pytest.raises(ArtifactNotFound):
        store.get("project-b", first.digest)


def test_retention_hold_and_tombstone_lifecycle() -> None:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    current = [now]
    store = FakeObjectStorage(clock=lambda: current[0])
    retained = store.put(
        "project-a",
        b"retained",
        retention_until=now + timedelta(days=1),
        hold=True,
    )

    with pytest.raises(ArtifactRetentionError):
        store.delete("project-a", retained.digest)
    assert store.eligible_for_deletion() == ()

    store.set_hold("project-a", retained.digest, False)
    assert store.eligible_for_deletion() == ()
    current[0] = now + timedelta(days=1)
    assert store.eligible_for_deletion()[0].digest == retained.digest

    deleted = store.purge_expired()
    assert deleted[0].tombstoned is True
    with pytest.raises(ArtifactNotFound):
        store.get("project-a", retained.digest)


def test_metadata_and_audit_redact_sensitive_values() -> None:
    store = FakeObjectStorage()
    handle = store.put(
        "project-a",
        b"secret-adjacent",
        metadata={"token": "raw-token", "note": "token=another-token"},
    )

    assert handle.safe_dict()["metadata"]["token"] == "***REDACTED***"
    assert "another-token" not in str(handle.safe_dict())
    assert all("raw-token" not in str(entry.safe_dict()) for entry in store.audit())


def test_explicit_delete_without_retention_is_audited() -> None:
    store = FakeObjectStorage()
    handle = store.put("project-a", b"delete-me")
    deleted = store.delete("project-a", handle.digest)

    assert deleted.tombstoned
    assert store.audit()[-1].action == "tombstoned"
