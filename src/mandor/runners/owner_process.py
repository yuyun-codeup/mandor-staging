"""Owner-operated POSIX acceptance process. No shell, plugins, or user commands."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

_LIMIT = 1_048_576
_TIMEOUT = 4
_APP = 0x4D445250
_JOB = (
    "import hashlib,sys;"
    "data=sys.stdin.buffer.read(1048577);"
    "sys.exit(0 if len(data)<=1048576 and "
    "hashlib.sha256(data).hexdigest()==sys.argv[1] else 2)"
)
_CODES = {0: ("succeeded", "digest_matched"), 2: ("failed", "digest_mismatch")}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class ProcessError(ValueError):
    """A user-safe failure code without any paths or file data."""


def _private_store(directory: Path) -> sqlite3.Connection:
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise ProcessError("posix_required")
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ProcessError("private_state_required")
    db = directory / "managed.sqlite"
    # Require a dedicated private directory, never an existing Mandor application database.
    for entry in directory.iterdir():
        try:
            meta = entry.lstat()
        except FileNotFoundError:
            if entry.name == "managed.sqlite-journal":
                continue  # SQLite may have just committed a concurrent transaction.
            raise
        if (
            entry.name not in ("managed.sqlite", "managed.sqlite-journal")
            or not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid()
            or meta.st_nlink != 1
            or meta.st_mode & 0o077
        ):
            raise ProcessError("unsafe_state_entry")
    fd = os.open(db, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    os.close(fd)
    conn = sqlite3.connect(db, timeout=2)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN IMMEDIATE")
        app = conn.execute("PRAGMA application_id").fetchone()[0]
        if app == 0:
            if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ProcessError("foreign_database")
            conn.execute(f"PRAGMA application_id={_APP}")
            conn.execute(
                "CREATE TABLE receipts (project TEXT, key TEXT, digest TEXT, state TEXT,"
                " reason TEXT, pid INTEGER, exit_code INTEGER, PRIMARY KEY(project,key))"
            )
            conn.execute(
                "CREATE TABLE events (project TEXT, key TEXT, phase TEXT,"
                " PRIMARY KEY(project,key,phase))"
            )
        elif app != _APP:
            raise ProcessError("foreign_database")
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise


def _open_input(path: Path):
    # Open without following the final symlink or blocking on a FIFO, then validate the fd.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > _LIMIT:
            raise ProcessError("invalid_input_file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _child(source, digest: str) -> tuple[str, str, int | None, int | None]:
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", "-c", _JOB, digest],
            stdin=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd="/", env={}, shell=False, close_fds=True,
        )
    except OSError:
        return "failed", "spawn_failed", None, None
    with proc:
        try:
            code = proc.wait(timeout=_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            return "timed_out", "deadline_exceeded", proc.pid, proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
    state, reason = _CODES.get(code, ("failed", "child_failed"))
    return state, reason, proc.pid, code


def _validate_row(row, phases: list[str]) -> None:
    digest, state, reason, pid, code = row
    private_pid = type(pid) is int and 0 < pid <= 2**31 - 1
    exit_code = type(code) is int and -255 <= code <= 255
    valid = False
    if state == "unknown":
        valid = reason == "claim_committed" and pid is None and code is None
    elif state == "succeeded":
        valid = reason == "digest_matched" and private_pid and exit_code and code == 0
    elif state == "failed" and reason == "spawn_failed":
        valid = pid is None and code is None
    elif state == "failed":
        valid = private_pid and exit_code and (
            (reason == "digest_mismatch" and code == 2)
            or (reason == "child_failed" and code not in (0, 2))
        )
    elif state == "timed_out":
        valid = reason == "deadline_exceeded" and private_pid and exit_code
    expected = ["claimed"] if state == "unknown" else ["claimed", "finished"]
    if (
        not valid or not isinstance(digest, str)
        or not re.fullmatch("[0-9a-f]{64}", digest) or phases != expected
    ):
        raise ProcessError("invalid_stored_receipt")


def _report(row, replayed: bool) -> dict:
    digest, state, reason, pid, code = row
    return {
        "source": "local_managed_process", "profile": "sha256-file-v1",
        "content_sha256": digest, "state": state, "reason": reason,
        "child_pid": pid, "exit_code": code, "replayed": replayed,
        "provider_live": False, "publish_authorized": False,
    }


def run_check(
    *, state_dir: Path, project: str, key: str, input_file: Path, sha256: str,
) -> dict:
    """Verify a pinned file once per (private store, project, key, profile).

    A durable conservative UNKNOWN is committed before starting the OS process.
    Replays return the receipt, never re-launch or kill a process named by a stored PID.
    """
    if not all(isinstance(s, str) and _NAME.fullmatch(s) for s in (project, key)):
        raise ProcessError("invalid_scope")
    if not isinstance(sha256, str) or not re.fullmatch("[a-f0-9]{64}", sha256):
        raise ProcessError("invalid_content_digest")
    with closing(_private_store(state_dir)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT digest,state,reason,pid,exit_code FROM receipts WHERE project=? AND key=?",
            (project, key),
        ).fetchone()
        if row:
            phases = [p[0] for p in conn.execute(
                "SELECT phase FROM events WHERE project=? AND key=? ORDER BY phase LIMIT 3",
                (project, key),
            )]
            _validate_row(row, phases)
            if row[0] != sha256:
                raise ProcessError("idempotency_conflict")
            return _report(row, True)
        with _open_input(input_file) as source:
            conn.execute(
                "INSERT INTO receipts VALUES(?,?,?,'unknown','claim_committed',NULL,NULL)",
                (project, key, sha256),
            )
            conn.execute("INSERT INTO events VALUES(?,?,'claimed')", (project, key))
            conn.commit()
            state, reason, pid, code = _child(source, sha256)
        # Compare and set, then append the audit transition in that same transaction.
        with conn:
            changed = conn.execute(
                "UPDATE receipts SET state=?,reason=?,pid=?,exit_code=?"
                " WHERE project=? AND key=? AND digest=? AND state='unknown'",
                (state, reason, pid, code, project, key, sha256),
            ).rowcount
            if changed != 1:
                raise ProcessError("receipt_conflict")
            conn.execute("INSERT INTO events VALUES(?,?,'finished')", (project, key))
        return _report((sha256, state, reason, pid, code), False)


def _args(parser):
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sha256", required=True)


def add_parser(commands):
    parser = commands.add_parser(
        "managed-process", help="verify one pinned local acceptance file in a fixed OS child",
        allow_abbrev=False,
    )
    _args(parser)


def run(args) -> int:
    try:
        report = run_check(
            state_dir=args.state_dir, project=args.project, key=args.key,
            input_file=args.input, sha256=args.sha256,
        )
    except ProcessError as exc:
        print(f"mandor: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print("mandor: local input or state unavailable", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0 if report["state"] == "succeeded" else 1


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    _args(cli)
    sys.exit(run(cli.parse_args()))
