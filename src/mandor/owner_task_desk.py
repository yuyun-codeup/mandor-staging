"""Export one frozen actual canonical graph for the existing read-only ReUI desk."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from mandor import owner_task as tasks
from mandor.dashboard.snapshot import SealedSnapshot
from mandor.orca.local import owned_path
from mandor.storage.sqlite import SQLiteStore


def seal(root: Path, project: str, run: str, destination: Path) -> dict:
    owned_path(destination.parent, directory=True, private=True)
    if not destination.is_absolute() or destination.is_relative_to(root):
        raise tasks.OwnerError("separate_private_snapshot_required")
    if os.path.lexists(destination):
        raise tasks.OwnerError("snapshot_already_exists")
    task, step, attempt, gate = tasks._ids(project, run)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".owner-desk-") as tmp:
        private = Path(tmp) / "sealed.sqlite"
        with tasks._store(root) as src, src.transaction() as source:
            evidence, _, _ = tasks._snapshot(source, root, project, run)
            # Only core, bounded graph rows. Never copy owner pins, credential bindings,
            # provider receipts, unrelated runs/projects, artifacts' bytes, or native state.
            selections = [
                ("projects", "project_id=?", (project,)),
                ("tasks", "task_id=? AND project_id=?", (task, project)),
                ("runs", "run_id=? AND project_id=?", (run, project)),
                ("steps", "step_id=? AND project_id=?", (step, project)),
                (
                    "leases",
                    "project_id=? AND resource_type='attempt' AND resource_id=?",
                    (project, attempt),
                ),
                ("attempts", "attempt_id=? AND project_id=?", (attempt, project)),
                ("jobs", "job_id=? AND project_id=?", ("dispatch:" + attempt, project)),
                ("gates", "gate_id=? AND project_id=?", (gate, project)),
                ("artifacts", "digest=? AND project_id=?", (evidence["artifact_sha256"], project)),
            ]
            labels = (
                "owner.dispatch.reserved",
                "owner.dispatch.unknown",
                "owner.artifact.review_pending",
            )
            for table, column, prefix in (
                ("audit_records", "audit_id", "audit:"),
                ("outbox_events", "event_id", "outbox:"),
            ):
                ids = [
                    prefix + "dispatch:" + attempt,
                    *[prefix + attempt + ":" + label for label in labels],
                ]
                selections.append(
                    (table, column + " IN (?,?,?,?) AND project_id=?", (*ids, project))
                )
            with SQLiteStore.open(private) as dest:
                dest._connection.execute("PRAGMA journal_mode=DELETE")
                with dest.transaction(immediate=True) as target:
                    for table, where, args in selections:
                        for row in source.execute(f"SELECT * FROM {table} WHERE {where}", args):
                            target.execute(
                                f"INSERT INTO {table} VALUES ({','.join('?' for _ in row)})",
                                tuple(row),
                            )
                    if target.execute("PRAGMA foreign_key_check").fetchone() is not None:
                        raise tasks.OwnerError("incomplete_desk_graph")
        private.chmod(0o400)
        with private.open("rb") as fd:
            os.fsync(fd.fileno())
        SealedSnapshot(private)
        os.link(private, destination, follow_symlinks=False)
        private.unlink()
        tasks._sync(destination.parent)
        SealedSnapshot(destination)
    return {
        "schema": 1,
        "source": "sealed_canonical_owner_task",
        "scope": "one_project_one_run",
        "attempt_state": evidence["attempt_state"],
        "artifact_sha256": evidence["artifact_sha256"],
        "decision": "HOLD",
        "publish_authorized": False,
        "release_authorized": False,
    }
