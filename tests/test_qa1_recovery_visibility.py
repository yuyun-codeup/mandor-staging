"""QA-1 recovery visibility tests for artifact and publish safety."""

from __future__ import annotations

from pathlib import Path

from mandor_lab.adapters import LocalScm
from mandor_lab.artifacts import LocalArtifactStore
from mandor_lab.scheduler import Scheduler
from mandor_lab.storage import SQLiteStore


def _artifact_path(root: Path, digest: str) -> Path:
    return root / digest[:2] / digest


def test_recovery_scan_records_artifact_and_target_drift_blockers(tmp_path) -> None:
    artifact_root = tmp_path / "artifacts"
    with SQLiteStore.open() as database:
        database.create_project("project", "QA project")
        database.create_task("task", "project", "Task")

        artifact_store = LocalArtifactStore(artifact_root)
        missing = artifact_store.put_bytes(b"missing artifact")
        corrupt = artifact_store.put_bytes(b"corrupt artifact")
        _artifact_path(artifact_root, missing.digest).unlink()
        _artifact_path(artifact_root, corrupt.digest).write_bytes(b"tampered")

        with database.transaction(immediate=True) as connection:
            for artifact_id, artifact in (("artifact-missing", missing), ("artifact-corrupt", corrupt)):
                connection.execute(
                    """
                    INSERT INTO artifacts(
                        artifact_id, project_id, digest, size_bytes, media_type,
                        backend, uri, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact_id,
                        "project",
                        artifact.digest,
                        artifact.size_bytes,
                        artifact.media_type,
                        "local",
                        artifact.uri,
                        "2026-01-01T00:00:00Z",
                    ),
                )
            connection.execute(
                """
                INSERT INTO publish_operations(
                    publish_operation_id, project_id, task_id, reviewed_head,
                    target_repository_role, target_ref, strategy, policy_revision,
                    state, observed_target_head
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "publish-1",
                    "project",
                    "task",
                    "reviewed-commit",
                    "local",
                    "main",
                    "direct",
                    "policy-1",
                    "queued",
                    "base-commit",
                ),
            )

        scm = LocalScm()
        scm.set_head("local", "main", "drifted-commit")
        scheduler = Scheduler(
            database,
            owner_id="worker-a",
            artifact_store=artifact_store,
            scm=scm,
        )
        recovery_ids = scheduler.recovery_scan(project_id="project")

        assert "recovery:artifact:artifact-missing" in recovery_ids
        assert "recovery:artifact:artifact-corrupt" in recovery_ids
        assert "recovery:publish_operation:publish-1" in recovery_ids
        assert database.fetch_one("publish_operations", "publish-1")["state"] == "reconciling"

        records = database._connection.execute(
            """
            SELECT resource_type, resource_id, reason, state
            FROM recovery_records
            WHERE project_id = ?
            ORDER BY recovery_id
            """,
            ("project",),
        ).fetchall()
        assert [(row["resource_type"], row["resource_id"], row["reason"], row["state"]) for row in records] == [
            ("artifact", "artifact-corrupt", "conflict", "blocked"),
            ("artifact", "artifact-missing", "artifact_missing", "blocked"),
            ("publish_operation", "publish-1", "target_drift", "blocked"),
        ]
        actions = {
            row["action"]
            for row in database._connection.execute(
                "SELECT action FROM audit_records WHERE project_id = ?",
                ("project",),
            )
        }
        assert "recovery.blocked" in actions
