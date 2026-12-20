"""Security and reliability acceptance tests for the local foundation slice."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability import AuditLog, audit_fingerprint, verify_audit_fingerprint
from mandor_lab.observability.redaction import redact
from mandor_lab.security import ReplayGuard, assert_secret_reference_only, ensure_contained_path
from mandor_lab.storage import SQLiteStore
from mandor_lab.storage.backup import backup_database, restore_database, verify_database


def test_secret_boundary_allows_references_but_rejects_raw_material() -> None:
    assert_secret_reference_only(
        {
            "secret_ref": "vault/mandor/publisher",
            "secret_revision": "rev-3",
            "nested": [{"task_id": "task-1"}],
        }
    )

    with pytest.raises(DomainError) as forbidden:
        assert_secret_reference_only({"publisher_token": "raw-token"})
    assert forbidden.value.code is ErrorCode.FORBIDDEN
    assert "publisher_token" in forbidden.value.details["path"]

    with pytest.raises(DomainError):
        assert_secret_reference_only("Authorization: Bearer raw-token")


def test_redaction_covers_keys_and_credential_shaped_text() -> None:
    payload = {
        "api-key": "raw-key",
        "message": "Authorization: Bearer raw-token",
        "nested": ["password=raw-password"],
    }
    redacted = redact(payload)
    assert redacted["api-key"] == "***REDACTED***"
    assert "raw-token" not in redacted["message"]
    assert "raw-password" not in redacted["nested"][0]


def test_workspace_path_containment_rejects_traversal_and_symlink_escape(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "ok.txt").write_text("ok")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")

    assert ensure_contained_path(workspace, "ok.txt") == workspace / "ok.txt"
    with pytest.raises(DomainError) as traversal:
        ensure_contained_path(workspace, "../outside.txt")
    assert traversal.value.code is ErrorCode.FORBIDDEN

    escape = workspace / "escape"
    escape.symlink_to(outside)
    with pytest.raises(DomainError) as symlink:
        ensure_contained_path(workspace, "escape")
    assert symlink.value.code is ErrorCode.FORBIDDEN


def test_callback_replay_guard_has_bounded_window() -> None:
    guard = ReplayGuard(window=timedelta(minutes=5))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    guard.claim("callback-1", now=now)
    with pytest.raises(DomainError) as replay:
        guard.claim("callback-1", now=now + timedelta(minutes=1))
    assert replay.value.code is ErrorCode.CONFLICT
    guard.claim("callback-1", now=now + timedelta(minutes=6))

    with pytest.raises(DomainError) as missing:
        guard.claim("")
    assert missing.value.code is ErrorCode.INVALID_REQUEST


def test_backup_restore_and_integrity_evidence(tmp_path: Path) -> None:
    backup_path = tmp_path / "backup" / "mandor.db"
    restored_path = tmp_path / "restore" / "mandor.db"
    with SQLiteStore.open() as database:
        database.create_project("project-1", "Demo")
        database.create_task("task-1", "project-1", "Backup me")
        manifest = backup_database(database._connection, backup_path)

    assert manifest.integrity_check == "ok"
    assert manifest.schema_version >= 2
    assert manifest.sha256 == verify_database(backup_path).sha256
    restored = restore_database(backup_path, restored_path)
    assert restored.integrity_check == "ok"

    with SQLiteStore.open(restored_path) as database:
        assert database.fetch_one("tasks", "task-1")["title"] == "Backup me"


def test_audit_fingerprint_detects_tampering(tmp_path: Path) -> None:
    with SQLiteStore.open(tmp_path / "audit.db") as database:
        database.create_project("project-1", "Demo")
        with database.transaction(immediate=True) as connection:
            AuditLog().append(
                connection,
                audit_id="audit-1",
                project_id="project-1",
                action="task.created",
                actor_id="system",
                payload={"task_id": "task-1"},
            )
        baseline = audit_fingerprint(database._connection, "project-1")
        assert verify_audit_fingerprint(
            database._connection,
            "project-1",
            baseline.digest,
        ) == baseline

        with database.transaction(immediate=True) as connection:
            connection.execute(
                "UPDATE audit_records SET action = ? WHERE audit_id = ?",
                ("tampered", "audit-1"),
            )
        with pytest.raises(DomainError) as mismatch:
            verify_audit_fingerprint(
                database._connection,
                "project-1",
                baseline.digest,
            )
        assert mismatch.value.code is ErrorCode.CONFLICT
