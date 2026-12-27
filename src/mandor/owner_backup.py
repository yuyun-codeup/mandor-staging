"""Private, scoped backup/restore of an operator-created owner task; never dispatches."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from mandor import owner_task as tasks
from mandor.orca.local import owned_path
from mandor.owner_backup_graph import CANDIDATE, CHECKSUM, graph, import_rows, schema
from mandor.storage.backup import backup_database, restore_database

_DB = "owner.sqlite"
_MANIFEST = "manifest.json"
_RECEIPT = "restore-receipt.json"
_MAX_DB = 16 * 1024 * 1024


def _file(path: Path, maximum: int) -> bytes:
    owned_path(path, directory=False, private=True)
    s = path.lstat()
    if s.st_nlink != 1 or not 0 < s.st_size <= maximum:
        raise ValueError("invalid private file")
    with path.open("rb") as src:
        raw = src.read(maximum + 1)
    if len(raw) != s.st_size:
        raise ValueError("file changed")
    return raw


def _path(path: Path) -> Path:
    p = path.absolute()
    if any(x in str(p) for x in ("?", "#", "%", "\x00")) or ".." in p.parts:
        raise ValueError("invalid local path")
    return p


def _db(root):
    path = root / _DB
    owned_path(root, directory=True, private=True)
    owned_path(path, directory=False, private=True)
    if (path.lstat().st_nlink != 1 or not 0 < path.lstat().st_size <= _MAX_DB
            or any(os.path.lexists(root / (_DB + s)) for s in ("-wal", "-shm", "-journal"))):
        raise ValueError("closed private database required")
    # Do not open a foreign or closed WAL file with SQLite: even a read-only
    # connection to a WAL-format file may create -wal/-shm in the source directory.
    with path.open("rb") as src:
        header = src.read(100)
    if (len(header) != 100 or header[:16] != b"SQLite format 3" + bytes(1)
            or header[18:20] != bytes((1, 1)) or int.from_bytes(header[68:72], "big") != tasks._APP):
        raise ValueError("closed canonical owner database required")
    return path


def _cas(root, status, data):
    sha = status["artifact_sha256"]
    cas, parent, prefix = tasks._cas(root, status["project_id"], status["attempt_id"], sha, create=True)
    ref = cas.put_bytes(data, media_type="text/plain", classification="restricted",
                        producer_attempt_id=status["attempt_id"])
    if ref.digest != sha or cas.get_bytes(sha) != data:
        raise ValueError("artifact mismatch")
    for directory in (prefix, parent, root):
        tasks._sync(directory)


def _inspect(root, pins, expected):
    _db(root)
    with tasks._store(root) as store, store.transaction() as c:
        rows, status, data = graph(c, root, pins, expected)
    return rows, status, data


def _strict_archive(root, status, marker=_MANIFEST):
    sha = status["artifact_sha256"]
    _, cas, leaf = tasks._cas(root, status["project_id"], status["attempt_id"], sha)
    if ({p.name for p in root.iterdir()} != {_DB, marker, cas.name}
            or {p.name for p in cas.iterdir()} != {leaf.name}
            or {p.name for p in leaf.iterdir()} != {sha, sha + ".json"}):
        raise ValueError("foreign archive entries")


def _manifest(rows, status, data, database_sha):
    return {"schema": "mandor.owner-backup.v1", "project": status["project_id"],
            "run": status["run_id"], "commit": status["commit_sha"], "attempt": status["attempt_id"],
            "artifact_sha256": tasks.digest(data), "artifact_bytes": len(data),
            "receipt_sha256": status["receipt_sha256"], "database_sha256": database_sha,
            "graph_sha256": tasks.digest(tasks.encode(rows)), "audit_count": len(rows["audit_records"]),
            "outbox_count": len(rows["outbox_events"]), "task_state": status["task_state"],
            "attempt_state": status["attempt_state"], "gate_state": status["gate_state"],
            "decision": "HOLD", "publish_authorized": False, "release_authorized": False}


def _write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as dst:
        dst.write(raw)
        dst.flush()
        os.fsync(dst.fileno())


def _proof(root, manifest_sha, graph_sha):
    folder, database = root.lstat(), (root / _DB).lstat()
    return tasks.encode({
        "schema": "mandor.owner-restore-receipt.v1", "manifest_sha256": manifest_sha,
        "graph_sha256": graph_sha, "restored_database_sha256": tasks.digest(_file(root / _DB, _MAX_DB)),
        "local_identity_sha256": tasks.digest(tasks.encode(
            [folder.st_dev, folder.st_ino, database.st_dev, database.st_ino])),
    }) + b"\n"


def verify_restored(archive: Path, restored: Path, pins: tuple, manifest_sha: str) -> dict:
    """Compare actual archive and reopened result, not the caller's status or a lone receipt."""
    project, run, commit, artifact = pins
    tasks._ids(project, run)
    if not (CANDIDATE.fullmatch(commit) and CHECKSUM.fullmatch(artifact)
            and CHECKSUM.fullmatch(manifest_sha)):
        raise ValueError("invalid pins")
    archive, restored = _path(archive), _path(restored)
    if archive.is_relative_to(restored) or restored.is_relative_to(archive):
        raise ValueError("distinct archive and restored copy required")
    for root in (archive, restored):
        _db(root)
    pin = _file(archive / _MANIFEST, 8192)
    if tasks.digest(pin) != manifest_sha:
        raise ValueError("manifest pin mismatch")
    supplied = json.loads(pin)
    if type(supplied) is not dict or supplied.get("database_sha256") != tasks.digest(_file(archive / _DB, _MAX_DB)):
        raise ValueError("pinned database bytes changed")
    with tempfile.TemporaryDirectory(prefix="mandor-reopen-") as tmp:
        with tasks._store(Path(tmp), create=True) as fresh, fresh.transaction() as c:
            schema_expected = schema(c)
        left, original, original_bytes = _inspect(archive, pins, schema_expected)
        right, result, restored_bytes = _inspect(restored, pins, schema_expected)
    _strict_archive(archive, original)
    _strict_archive(restored, result, _RECEIPT)
    actual = _manifest(left, original, original_bytes, tasks.digest(_file(archive / _DB, _MAX_DB)))
    if (tasks.encode(actual) + b"\n" != pin or left != right or result != original
            or original_bytes != restored_bytes
            or _file(restored / _RECEIPT, 2048) != _proof(restored, manifest_sha, actual["graph_sha256"])
            or tasks.read_status(restored, project, run) != original):
        raise ValueError("unverified restore provenance")
    return {"schema": "mandor.owner-backup-result.v1", "operation": "verify", "manifest_sha256": manifest_sha,
            "graph_sha256": actual["graph_sha256"], "artifact_sha256": artifact, "project": project,
            "run": run, "commit": commit, "audit_count": actual["audit_count"], "outbox_count": actual["outbox_count"],
            "fresh_reopen_verified": True, "provider_used": False, "decision": "HOLD",
            "publish_authorized": False, "release_authorized": False}


def rehearse(operation, source, destination, pins, manifest_sha=None):
    project, run, commit, artifact = pins
    tasks._ids(project, run)
    if (operation not in {"snapshot", "restore"} or not CANDIDATE.fullmatch(commit)
            or not CHECKSUM.fullmatch(artifact)
            or (operation == "restore" and not CHECKSUM.fullmatch(manifest_sha or ""))):
        raise ValueError("invalid operation or required independent pin")
    root, output = _path(source), _path(destination)
    owned_path(root, directory=True, private=True)
    owned_path(output.parent, directory=True, private=True)
    if (os.path.lexists(output) or output.is_relative_to(root) or root.is_relative_to(output)
            or not output.name or output.name in {".", ".."}):
        raise ValueError("fresh disjoint private location required")
    _db(root)
    with tempfile.TemporaryDirectory(prefix=".owner-rehearsal-", dir=output.parent) as tmp:
        work = Path(tmp)
        canonical = work / "canonical"
        canonical.mkdir(mode=0o700)
        payload = work / "result"
        payload.mkdir(mode=0o700)
        with tasks._store(canonical, create=True) as fresh, fresh.transaction() as c:
            expected_schema = schema(c)
        if operation == "restore":
            raw = _file(root / _MANIFEST, 8192)
            if tasks.digest(raw) != manifest_sha:
                raise ValueError("archive manifest differs from operator pin")
            supplied = json.loads(raw)
            # Validate the DB fingerprint before allowing SQLite to consume the archive.
            if type(supplied) is not dict or supplied.get("database_sha256") != tasks.digest(_file(root / _DB, _MAX_DB)):
                raise ValueError("archive database mismatch")
        rows, status, data = _inspect(root, pins, expected_schema)
        if operation == "snapshot":
            # A logical export first: no raw source pages, deleted material, credentials,
            # native provider journals, Git files or unused tables are copied.
            with tasks._store(canonical, write=True) as fresh, fresh.transaction(immediate=True) as c:
                import_rows(c, rows)
            with tasks._store(canonical) as fresh, fresh.transaction() as c:
                database = backup_database(c, payload / _DB)
            manifest = _manifest(rows, status, data, database.sha256)
        else:
            _strict_archive(root, status)
            independent = _manifest(rows, status, data, tasks.digest(_file(root / _DB, _MAX_DB)))
            if raw != tasks.encode(independent) + b"\n":
                raise ValueError("stored graph or pinned artifact mismatch")
            manifest = independent
            restore_database(root / _DB, payload / _DB)
        _cas(payload, status, data)
        # Reopen through the same read-only canonical query as owner-task status.
        again, restored, copied = _inspect(payload, pins, expected_schema)
        if (rows != again or restored != status or copied != data
                or tasks.read_status(payload, project, run) != status):
            raise ValueError("fresh reopen disagrees with source graph or bytes")
        out = tasks.encode(manifest) + b"\n"
        if operation == "snapshot":
            _write(payload / _MANIFEST, out)
            _strict_archive(payload, status)
        else:
            _write(payload / _RECEIPT, _proof(payload, manifest_sha, manifest["graph_sha256"]))
            _strict_archive(payload, status, _RECEIPT)
        # Chmod protects against casual edits; this copy contains no execution credentials.
        for name in [_DB, _MANIFEST if operation == "snapshot" else _RECEIPT]:
            (payload / name).chmod(0o400)
        tasks._sync(payload)
        output.mkdir(mode=0o700)  # Exclusive reservation: never replace an existing directory.
        try:
            os.replace(payload, output)
        except OSError:
            output.rmdir()
            raise
        tasks._sync(output.parent)
    return {"schema": "mandor.owner-backup-result.v1", "operation": operation,
            "manifest_sha256": hashlib.sha256(out).hexdigest(), "project": project, "run": run,
            "commit": commit, "artifact_sha256": artifact, "graph_sha256": manifest["graph_sha256"],
            "audit_count": manifest["audit_count"], "outbox_count": manifest["outbox_count"],
            "fresh_reopen_verified": True, "provider_used": False, "decision": "HOLD",
            "publish_authorized": False, "release_authorized": False}


def add_parser(commands):
    parser = commands.add_parser("owner-backup", help="rehearse an isolated owner task backup and restore",
                                 allow_abbrev=False)
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("snapshot", "restore", "verify"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--project", required=True)
        p.add_argument("--run", required=True)
        p.add_argument("--commit", required=True)
        p.add_argument("--artifact-sha256", required=True)
        p.add_argument("--restored" if name == "verify" else "--output", dest="output", required=True, type=Path)
        if name == "snapshot":
            p.add_argument("--state-dir", dest="source", required=True, type=Path)
        else:
            p.add_argument("--archive", dest="source", required=True, type=Path)
            p.add_argument("--manifest-sha256", required=True)


def run(args):
    try:
        pins = (args.project, args.run, args.commit, args.artifact_sha256)
        if args.operation == "verify":
            result = verify_restored(args.source, args.output, pins, args.manifest_sha256)
        else:
            result = rehearse(args.operation, args.source, args.output, pins, getattr(args, "manifest_sha256", None))
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:  # noqa: BLE001 - raw SQLite, paths and provider content are private.
        print("mandor: owner backup refused; check the closed source, scope, pins and fresh destination",
              file=sys.stderr)
        return 1
