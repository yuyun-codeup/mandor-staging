"""Post-commit delivery to one explicitly enrolled local Maildir; never send SMTP."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path

from mandor.sandbox_review import digest
from mandor.storage.sqlite import SQLiteStore

_EVENT = re.compile(r"review-event-([0-9a-f]{64})-([1-9][0-9]{0,15})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DECISIONS = {"approval_observed", "changes_requested", "dismissed", "other_changes_requested",
              "stale_review", "no_review"}
_LIMIT = 3
_NAMES = ("tmp", "new", "cur")
_DIR = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
_MARK = ".mandor-destination"


def _schema(con):
    con.execute("""CREATE TABLE IF NOT EXISTS sandbox_maildir (
        project_id TEXT PRIMARY KEY REFERENCES projects(project_id), nonce TEXT NOT NULL,
        signature TEXT NOT NULL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS sandbox_maildir_delivery (
        event_id TEXT PRIMARY KEY REFERENCES outbox_events(event_id),
        message_digest TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL)""")


def _dir(fd: int) -> list[int]:
    meta = os.fstat(fd)
    if not (stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and meta.st_mode & 0o077 == 0):
        raise ValueError("private operator directory required")
    return [meta.st_dev, meta.st_ino]


def _bytes(fd: int, name: str, cap: int) -> bytes:
    raw = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(raw, "rb") as src:
        meta = os.fstat(src.fileno())
        if not (
            stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and meta.st_mode & 0o077 == 0
            and meta.st_size <= cap
        ):
            raise ValueError("untrusted maildir entry")
        data = src.read(cap + 1)
    if len(data) > cap:
        raise ValueError("oversized maildir entry")
    return data


@contextmanager
def _open(maildir: Path) -> Iterator[tuple[int, dict[str, int], str]]:
    with ExitStack() as stack:
        root = os.open(maildir, _DIR)
        stack.callback(os.close, root)
        fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signature = {"root": _dir(root)}
        fds = {}
        for name in _NAMES:
            fd = os.open(name, _DIR, dir_fd=root)
            stack.callback(os.close, fd)
            signature[name] = _dir(fd)
            fds[name] = fd
        yield root, fds, json.dumps(signature, sort_keys=True)


def check_store_binding(store: SQLiteStore, config: dict) -> None:
    """Recompute the original #207 selection binding; project name alone is insufficient."""
    with store.transaction() as con:
        row = con.execute("""SELECT c.scope,c.digest,b.content FROM sandbox_review_cursor c
            JOIN sandbox_review_bytes b ON c.digest=b.digest WHERE c.singleton=1
            AND length(b.content)<=8192""").fetchone()
    if row is None:
        raise ValueError("no committed review")
    report = json.loads(row[2])
    ids = [report[k] for k in ("run_id", "run_attempt", "issue_number", "pr_number", "reviewer_id")]
    if (digest(report) != row[1] or report["project_id"] != config["project_id"]
            or digest({"config": config, "selection": ids}) != row[0]):
        raise ValueError("review store binding mismatch")


def enroll(store: SQLiteStore, project: str, maildir: Path) -> None:
    """Create a new private destination. Never adopt or silently rebind an existing mailbox."""
    with store.transaction(immediate=True) as con:
        _schema(con)
        if (
            not con.execute("SELECT 1 FROM projects WHERE project_id=?", (project,)).fetchone()
            or con.execute("SELECT 1 FROM sandbox_maildir").fetchone()
        ):
            raise ValueError("missing project or already enrolled")
        maildir.mkdir(mode=0o700)
        # The containing directory must be trusted by the operator.
        for name in _NAMES:
            (maildir / name).mkdir(mode=0o700)
        with _open(maildir) as (root, _, signature):
            nonce = secrets.token_hex(32)
            fd = os.open(_MARK, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=root)
            with os.fdopen(fd, "wb") as marker:
                marker.write(nonce.encode("ascii"))
                marker.flush()
                os.fsync(marker.fileno())
            os.fsync(root)
            con.execute("INSERT INTO sandbox_maildir VALUES(?,?,?)", (project, nonce, signature))


def _message(con: sqlite3.Connection, project: str, event_id: str) -> bytes:
    match = _EVENT.fullmatch(event_id)
    if not match:
        raise ValueError("invalid event reference")
    row = con.execute("SELECT event_type,payload_json,created_at FROM outbox_events "
                      "WHERE project_id=? AND event_id=?", (project, event_id)).fetchone()
    if not row or row[0] != "sandbox.review.observed":
        raise ValueError("event not found")
    data = json.loads(row[1])
    scope, seq = match[1], int(match[2])
    if not (
        type(data) is dict and set(data) == {"scope_sha256", "sequence", "artifact_sha256",
                                             "decision", "publish_authorized"}
        and data["scope_sha256"] == scope and type(data["sequence"]) is int and data["sequence"] == seq
        and type(data["artifact_sha256"]) is str and _DIGEST.fullmatch(data["artifact_sha256"])
        and data["decision"] in _DECISIONS and data["publish_authorized"] is False
    ):
        raise ValueError("invalid event")
    sha, decision = data["artifact_sha256"], data["decision"]
    blob = con.execute("SELECT b.content FROM sandbox_review_bytes b JOIN artifacts a "
                       "ON a.digest=b.digest WHERE a.project_id=? AND b.digest=? AND "
                       "a.backend='sandbox_review_sqlite' AND length(b.content)<=8192",
                       (project, sha)).fetchone()
    if not blob or hashlib.sha256(blob[0]).hexdigest() != sha:
        raise ValueError("missing or changed observation")
    report = json.loads(blob[0])
    if not (report.get("decision") == decision and report.get("project_id") == project
            and report.get("publish_authorized") is False and report.get("release_authorized") is False):
        raise ValueError("event does not match observation")
    audit = con.execute("SELECT payload_json FROM audit_records WHERE project_id=? AND audit_id=? "
                        "AND action='observe_github_review'",
                        (project, f"review-audit-{scope}-{seq}")).fetchone()
    if not audit or json.loads(audit[0]) != {
        "artifact_id": f"review-artifact-{sha}", "run_id": f"review-run-{scope}",
        "sequence": seq, "decision": decision, "publish_authorized": False,
    }:
        raise ValueError("event does not match committed audit")
    date = datetime.fromisoformat(row[2])
    if date.tzinfo is None:
        raise ValueError("invalid event timestamp")
    lines = ["From: mandor@localhost", "To: operator@localhost",
             f"Date: {format_datetime(date.astimezone(UTC))}",
             f"Message-ID: <{event_id}@mandor.local>", "Subject: Mandor sandbox review observation",
             "Content-Type: text/plain; charset=us-ascii", "",
             f"Decision: {decision}", f"Sequence: {seq}", f"Artifact-SHA256: {sha}",
             "Publish authorized: false", "Release authorized: false", ""]
    return "\r\n".join(lines).encode("ascii")


def _located(fds: dict[str, int], stem: str, message: bytes) -> str:
    hits = []
    for where in ("new", "cur"):
        with os.scandir(fds[where]) as entries:
            for i, entry in enumerate(entries):
                if i >= 4096:
                    raise ValueError("maildir inspection limit")
                name = entry.name
                if name == stem or (where == "cur" and name.startswith(stem + ":2,")):
                    hits.append((where, name))
    if not hits:
        return "absent"
    if len(hits) != 1 or _bytes(fds[hits[0][0]], hits[0][1], len(message)) != message:
        return "conflict"
    return "exact"


def deliver(store: SQLiteStore, project: str, event_id: str, maildir: Path) -> str:
    with _open(maildir) as (root, fds, signature):
        consumer = "local_maildir"
        with store.transaction(immediate=True) as con:
            _schema(con)
            binding = con.execute("SELECT nonce,signature FROM sandbox_maildir WHERE project_id=?",
                                  (project,)).fetchone()
            if not binding or signature != binding[1] or _bytes(root, _MARK, 64) != binding[0].encode():
                raise ValueError("destination is not enrolled")
            message = _message(con, project, event_id)
            checksum = hashlib.sha256(message).hexdigest()
            stem = "mandor-" + hashlib.sha256(event_id.encode("ascii")).hexdigest()
            row = con.execute("SELECT message_digest,state,attempts FROM sandbox_maildir_delivery "
                              "WHERE event_id=?", (event_id,)).fetchone()
            if row and row[0] != checksum:
                raise ValueError("message changed")
            receipt = con.execute("SELECT 1 FROM outbox_deliveries WHERE event_id=? AND consumer_id=?",
                                  (event_id, consumer)).fetchone()
            if receipt:
                if not row or row[1] != "delivered":
                    raise ValueError("inconsistent receipt")
                return "already_delivered"
            if row and row[1] == "dead_letter":
                return "dead_letter"
            found = _located(fds, stem, message)
            attempts = row[2] if row else 0
            recovering = row and attempts > 0 and row[1] in {"attempting", "unknown"} and found == "exact"
            if not recovering:
                if found != "absent" or (row and row[1] != "retryable"):
                    con.execute("""INSERT INTO sandbox_maildir_delivery VALUES(?,?,?,?)
                        ON CONFLICT(event_id) DO UPDATE SET state='unknown'""",
                                (event_id, checksum, "unknown", attempts))
                    return "unknown"
                attempts += 1
                con.execute("""INSERT INTO sandbox_maildir_delivery VALUES(?,?,?,?) ON CONFLICT(event_id)
                    DO UPDATE SET state=excluded.state,attempts=excluded.attempts""",
                            (event_id, checksum, "attempting", attempts))
        if not recovering:
            linked = False
            temp = "mandor-" + secrets.token_hex(16)
            created = False
            try:
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=fds["tmp"])
                created = True
                with os.fdopen(fd, "wb") as out:
                    out.write(message)
                    out.flush()
                    os.fsync(out.fileno())
                linked = True  # From here visibility is ambiguous on error; do not resend.
                os.link(temp, stem, src_dir_fd=fds["tmp"], dst_dir_fd=fds["new"],
                        follow_symlinks=False)
            except OSError:
                state = "unknown" if linked else "dead_letter" if attempts >= _LIMIT else "retryable"
                with store.transaction(immediate=True) as con:
                    con.execute("UPDATE sandbox_maildir_delivery SET state=? WHERE event_id=?",
                                (state, event_id))
                    if state == "dead_letter":
                        con.execute("""INSERT INTO dead_letters(dead_letter_id,project_id,reason,
                                    payload_json,created_at) VALUES(?,?,?,?,?)""",
                                    (f"maildir-{stem}", project, "maildir_retry_exhausted",
                                     json.dumps({"event_id": event_id, "attempts": attempts}),
                                     datetime.now(UTC).isoformat()))
                return state
            finally:
                if created:
                    try:
                        os.unlink(temp, dir_fd=fds["tmp"])
                    except OSError:
                        # Temp cleanup cannot change whether the target became visible.
                        pass
        # Persist visible directory entries before marking the durable queue receipt.
        try:
            os.fsync(fds["new"])
            os.fsync(fds["cur"])
            with store.transaction(immediate=True) as con:
                receipt = con.execute("SELECT 1 FROM outbox_deliveries WHERE event_id=? AND consumer_id=?",
                                      (event_id, consumer)).fetchone()
                if receipt:
                    proof = con.execute("SELECT message_digest,state FROM sandbox_maildir_delivery "
                                        "WHERE event_id=?", (event_id,)).fetchone()
                    if not proof or tuple(proof) != (checksum, "delivered"):
                        raise ValueError("inconsistent concurrent receipt")
                    return "already_delivered"
                con.execute("INSERT INTO outbox_deliveries(event_id,consumer_id,delivered_at,attempts) "
                            "VALUES(?,?,?,?)", (event_id, consumer, datetime.now(UTC).isoformat(), attempts))
                con.execute("UPDATE sandbox_maildir_delivery SET state='delivered' WHERE event_id=?",
                            (event_id,))
        except (sqlite3.Error, OSError):
            # It may already be in the reader's mailbox. Reconcile, never blind retry.
            return "unknown"
        return "reconciled" if recovering else "delivered"
