"""Atomic historical imports in a dedicated private operator-owned SQLite store."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from mandor.sandbox_review import _canonical, digest
from mandor.storage.sqlite import SQLiteStore

_DB = "mandor-review.sqlite"
_APP_ID = 1297240658


def _private(meta: os.stat_result) -> bool:
    return meta.st_uid == os.getuid() and meta.st_mode & 0o077 == 0


@contextmanager
def open_store(directory: Path) -> Iterator[SQLiteStore]:
    """Require an exclusively controlled directory. Never migrate an arbitrary operator DB."""
    directory.mkdir(mode=0o700, exist_ok=True)
    meta = directory.lstat()
    if not stat.S_ISDIR(meta.st_mode) or not _private(meta):
        raise ValueError("private store directory required")
    entries = set()
    for child in directory.iterdir():
        entries.add(child.name)
        meta = child.lstat()
        if not (
            child.name in {_DB, _DB + "-shm", _DB + "-wal", _DB + "-journal"}
            and stat.S_ISREG(meta.st_mode) and _private(meta) and meta.st_nlink == 1
        ):
            raise ValueError("unexpected store entry")
    if entries and _DB not in entries:
        raise ValueError("orphaned database sidecars")
    db = directory / _DB
    try:
        fd = os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        # Even a mode=ro SQLite handle can create sidecars for an unsealed WAL DB.
        # Inspect the file header first without letting SQLite touch a foreign store.
        fd = os.open(db, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src:
            meta = os.fstat(src.fileno())
            if not (stat.S_ISREG(meta.st_mode) and _private(meta) and meta.st_nlink == 1):
                raise ValueError("foreign store")
            header = src.read(100)
        if not (
            len(header) == 100 and header[:16] == b"SQLite format 3" + bytes(1)
            and int.from_bytes(header[68:72], "big") == _APP_ID
        ):
            raise ValueError("foreign store")
    else:
        os.close(fd)
        new = sqlite3.connect(db)
        try:
            new.execute(f"PRAGMA application_id = {_APP_ID}")
        finally:
            new.close()
    with SQLiteStore.open(db) as store:
        with store.transaction(immediate=True) as con:
            # Observations must never enter the canonical scheduler task/run tables.
            con.execute("""CREATE TABLE IF NOT EXISTS sandbox_review_tasks (
                task_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
                issue_id INTEGER NOT NULL, issue_number INTEGER NOT NULL,
                UNIQUE(project_id, task_id))""")
            con.execute("""CREATE TABLE IF NOT EXISTS sandbox_review_runs (
                run_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, task_id TEXT NOT NULL,
                provider_run_id INTEGER NOT NULL, run_attempt INTEGER NOT NULL,
                workflow_id INTEGER NOT NULL, head_sha TEXT NOT NULL,
                FOREIGN KEY(project_id,task_id) REFERENCES sandbox_review_tasks(project_id,task_id)
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS sandbox_review_cursor (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), scope TEXT NOT NULL,
                seq INTEGER NOT NULL, digest TEXT NOT NULL)""")
            con.execute("""CREATE TABLE IF NOT EXISTS sandbox_review_bytes (
                digest TEXT PRIMARY KEY, content BLOB NOT NULL)""")
        yield store


def revision(store: SQLiteStore, scope: str) -> int:
    with store.transaction() as con:
        row = con.execute("SELECT scope,seq FROM sandbox_review_cursor WHERE singleton=1").fetchone()
    if row is None:
        return 0
    if row[0] != scope:
        raise ValueError("store belongs to another selection")
    return row[1]


def record(store: SQLiteStore, scope: str, expected: int, report: dict) -> tuple[int, bool]:
    """Persist observed task/run, immutable artifact bytes/link and audit in one transaction."""
    project, body, checksum = report["project_id"], _canonical(report), digest(report)
    now = datetime.now(UTC).isoformat()
    task, run = f"review-task-{scope}", f"review-run-{scope}"
    with store.transaction(immediate=True) as con:
        row = con.execute("SELECT scope,seq,digest FROM sandbox_review_cursor").fetchone()
        if row is not None and row[0] != scope:
            raise ValueError("store belongs to another selection")
        if (row[1] if row else 0) != expected:
            raise ValueError("concurrent observation; reacquire evidence")
        if row:
            existing = con.execute("SELECT content FROM sandbox_review_bytes WHERE digest=?",
                                   (row[2],)).fetchone()
            if not existing:
                raise ValueError("previous observation missing")
            previous = json.loads(existing[0])
            keys = ("issue_id", "pr_id", "pr_author_id")
            if digest(previous) != row[2] or any(previous[k] != report[k] for k in keys):
                raise ValueError("previous observation or provider identity changed")
            if row[2] == checksum:
                return expected, True
        if not row:
            con.execute("INSERT INTO projects(project_id,name,created_at) VALUES(?,?,?)",
                        (project, "Sandbox review observations", now))
            con.execute("INSERT INTO sandbox_review_tasks VALUES(?,?,?,?)",
                        (task, project, report["issue_id"], report["issue_number"]))
            con.execute("INSERT INTO sandbox_review_runs VALUES(?,?,?,?,?,?,?)",
                        (run, project, task, report["run_id"], report["run_attempt"],
                         report["workflow_id"], report["head_sha"]))
        artifact = f"review-artifact-{checksum}"
        con.execute("""INSERT INTO artifacts(artifact_id,project_id,digest,size_bytes,
            media_type,backend,uri,created_at) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(artifact_id) DO NOTHING""", (
                artifact, project, checksum, len(body), "application/json",
                "sandbox_review_sqlite", f"urn:mandor:sandbox-review:{checksum}", now))
        con.execute("INSERT INTO sandbox_review_bytes VALUES(?,?) ON CONFLICT(digest) DO NOTHING",
                    (checksum, body))
        seq = expected + 1
        con.execute("INSERT INTO audit_records(audit_id,project_id,action,actor_id,occurred_at,"
                    "payload_json) VALUES(?,?,?,?,?,?)", (
                        f"review-audit-{scope}-{seq}", project, "observe_github_review", "operator",
                        now, json.dumps({"artifact_id": artifact, "run_id": run, "sequence": seq,
                                         "decision": report["decision"], "publish_authorized": False})
                    ))
        event = {"scope_sha256": scope, "sequence": seq, "artifact_sha256": checksum,
                 "decision": report["decision"], "publish_authorized": False}
        con.execute("""INSERT INTO outbox_events(event_id,project_id,event_type,payload_json,
                    created_at,available_at) VALUES(?,?,?,?,?,?)""", (
                        f"review-event-{scope}-{seq}", project, "sandbox.review.observed",
                        json.dumps(event, sort_keys=True), now, now,
                    ))
        con.execute("""INSERT INTO sandbox_review_cursor VALUES(1,?,?,?)
            ON CONFLICT(singleton) DO UPDATE SET seq=excluded.seq,digest=excluded.digest""",
                    (scope, seq, checksum))
        return seq, False
