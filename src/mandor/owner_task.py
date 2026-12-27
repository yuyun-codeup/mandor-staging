"""Durable, at-most-once sandbox coding tasks on Mandor's canonical SQLite graph."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import secrets
import sqlite3
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mandor.artifacts.local import LocalArtifactStore
from mandor.domain.states import AttemptState, RunState, StepState, TaskState
from mandor.domain.transitions import transition
from mandor.orca.local import owned_path
from mandor.plugins.models import scope_id
from mandor.scheduler import Scheduler
from mandor.storage.sqlite import SQLiteStore

_APP = 0x4D4F5431
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PROFILES = {"codex": "codex-cli", "claude": "claude-code", "grok": "grok"}
TYPES = {
    "tasks": ("task_id", TaskState),
    "runs": ("run_id", RunState),
    "steps": ("step_id", StepState),
    "attempts": ("attempt_id", AttemptState),
}


class OwnerError(ValueError):
    """Only fixed reason codes may reach the CLI."""


def encode(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sync(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _now():
    return datetime.now(UTC)


def _ts(t):
    return t.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _ids(project, run):
    scope_id(project)
    scope_id(run)
    stem = digest(encode([project, run]))[:32]
    return "task-" + stem, "step-" + stem, "attempt-" + stem, "gate-" + stem


@contextmanager
def _store(root: Path, *, create=False, write=False):
    owned_path(root, directory=True, private=True)
    path = root / "owner.sqlite"
    fresh = False
    if create:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
            fresh = True
    owned_path(path, directory=False, private=True)
    if path.stat().st_nlink != 1:
        raise OwnerError("unsafe_owner_database")
    for suffix in ("-wal", "-shm", "-journal"):
        side = path.with_name(path.name + suffix)
        try:
            meta = side.lstat()
        except FileNotFoundError:
            # A matching rollback journal may disappear when a competing writer commits.
            continue
        if (
            suffix != "-journal"
            or not stat.S_ISREG(meta.st_mode)
            or meta.st_nlink != 1
            or meta.st_uid != os.geteuid()
            or meta.st_mode & 0o077
        ):
            raise OwnerError("unsupported_database_sidecar")
    mode = "rw" if create or write else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=5, isolation_level=None)
    store = SQLiteStore(db)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=EXTRA")
        if fresh:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise OwnerError("durable_database_required")
            store.migrate()
            with store.transaction(immediate=True) as c:
                c.execute(f"PRAGMA application_id={_APP}")
                c.execute("""CREATE TABLE owner_task_intents(
                    project TEXT NOT NULL, run TEXT PRIMARY KEY,
                    selection TEXT NOT NULL, bound_hash TEXT NOT NULL,
                    native_receipt TEXT, receipt_sha TEXT, artifact_sha TEXT, native_slot TEXT,
                    FOREIGN KEY(project,run) REFERENCES runs(project_id,run_id)
                )""")
            _sync(root)
        if (
            db.execute("PRAGMA application_id").fetchone()[0] != _APP
            or db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
        ):
            raise OwnerError("not_an_owner_task_store")
        if mode == "ro":
            db.execute("PRAGMA query_only=ON")
        yield store
    finally:
        db.close()


@dataclass(frozen=True)
class Selection:
    project: str
    run: str
    provider: str
    model: str
    commit: str
    source_sha256: str
    file: str
    plugin_revision: int
    checkout_identity: str
    registry_identity: str
    credential_binding: str

    def __post_init__(self):
        _ids(self.project, self.run)
        if self.provider == "claude" and self.model != "haiku":
            raise OwnerError("unsupported_model")
        if self.provider == "codex" and not re.fullmatch(
            r"(?:gpt-|o[1-9](?:-|$))[A-Za-z0-9.-]{0,60}", self.model
        ):
            raise OwnerError("unsupported_model")
        if self.provider == "grok" and (
            not re.fullmatch(r"grok-[0-9][a-z0-9.-]{0,63}", self.model)
            or any(x in self.model for x in ("multi-agent", "audio", "video", "image"))
        ):
            raise OwnerError("unsupported_model")
        if (
            self.provider not in _PROFILES
            or not re.fullmatch(r"[a-zA-Z0-9.-]{1,80}", self.model)
            or not re.fullmatch(r"[a-f0-9]{40}", self.commit)
            or not all(
                _DIGEST.fullmatch(x)
                for x in (
                    self.source_sha256,
                    self.checkout_identity,
                    self.registry_identity,
                    self.credential_binding,
                )
            )
            or type(self.plugin_revision) is not int
            or self.plugin_revision < 1
            or not self.file
            or len(self.file) > 180
        ):
            raise OwnerError("invalid_task_binding")

    @property
    def binding(self):
        return digest(encode(vars(self)))


def _event(c, s: Selection, attempt: str, label: str, now: str):
    payload = json.dumps(
        {
            "run_id": s.run,
            "attempt_id": attempt,
            "provider": s.provider,
            "publish_authorized": False,
        },
        sort_keys=True,
    )
    for sql, values in (
        (
            (
                "INSERT INTO audit_records(audit_id,project_id,action,actor_id,occurred_at,payload_json) "
                "VALUES(?,?,?,?,?,?)"
            ),
            (f"audit:{attempt}:{label}", s.project, label, "owner", now, payload),
        ),
        (
            (
                "INSERT INTO outbox_events(event_id,project_id,event_type,payload_json,created_at,available_at) "
                "VALUES(?,?,?,?,?,?)"
            ),
            (f"outbox:{attempt}:{label}", s.project, label, payload, now, now),
        ),
    ):
        c.execute(sql, values)


def enqueue(root: Path, s: Selection) -> dict:
    task, step, attempt, _ = _ids(s.project, s.run)
    with _store(root, create=True) as store:

        def prepare(c):
            row = c.execute(
                "SELECT bound_hash FROM owner_task_intents WHERE run=?", (s.run,)
            ).fetchone()
            if row is not None:
                if row[0] != s.binding:
                    raise OwnerError("run_key_conflict")
                return
            now = _ts(_now())
            c.execute(
                "INSERT OR IGNORE INTO projects(project_id,name,created_at) VALUES(?,?,?)",
                (s.project, s.project, now),
            )
            c.execute(
                "INSERT INTO tasks(task_id,project_id,title,state,created_at) VALUES(?,?,?,?,?)",
                (task, s.project, "Owner sandbox code review", "ready", now),
            )
            store._insert_run(
                c,
                s.run,
                s.project,
                task,
                workflow_id="owner-code-review",
                workflow_version="1",
                engine_id="builtin",
                engine_version="1",
                config_revision_id=f"{_PROFILES[s.provider]}:{s.plugin_revision}",
                state="pending",
            )
            c.execute(
                "INSERT INTO steps(step_id,project_id,run_id,kind,role,state) VALUES(?,?,?,?,?,?)",
                (step, s.project, s.run, "owner-code-review", "worker", "ready"),
            )
            c.execute(
                "INSERT INTO owner_task_intents(project,run,selection,bound_hash) VALUES(?,?,?,?)",
                (s.project, s.run, encode(vars(s)).decode(), s.binding),
            )

        Scheduler(store, owner_id="owner").schedule_attempt(
            project_id=s.project,
            run_id=s.run,
            step_id=step,
            actor_id="owner",
            runner_id=_PROFILES[s.provider],
            idempotency_key=s.run,
            attempt_id=attempt,
            prepare_graph=prepare,
            job_kind="owner_review",
        )
    return read_status(root, s.project, s.run)


def _move(c, table, s: Selection, key, *states):
    pk, enum = TYPES[table]
    for before, after in itertools.pairwise(states):
        transition(enum(before), enum(after))
        changed = c.execute(
            f"UPDATE {table} SET state=?,version=version+1 WHERE {pk}=? "
            "AND project_id=? AND state=?",
            (after, key, s.project, before),
        )
        if changed.rowcount != 1:
            raise OwnerError("canonical_state_conflict")


def _bound(c, s):
    row = c.execute(
        "SELECT * FROM owner_task_intents WHERE project=? AND run=?", (s.project, s.run)
    ).fetchone()
    if (
        row is None
        or row["bound_hash"] != s.binding
        or row["selection"] != encode(vars(s)).decode()
    ):
        raise OwnerError("task_binding_changed")
    return row


def claim(store: SQLiteStore, s: Selection, *, now, ttl=timedelta(minutes=8)) -> int:
    task, step, attempt, _ = _ids(s.project, s.run)
    if not timedelta(0) < ttl <= timedelta(minutes=15):
        raise OwnerError("invalid_lease_window")
    with store.transaction(immediate=True) as c:
        _bound(c, s)
        if (
            c.execute(
                "UPDATE owner_task_intents SET native_slot=? WHERE project=? AND run=? "
                "AND native_slot IS NULL",
                (secrets.token_hex(16), s.project, s.run),
            ).rowcount
            != 1
        ):
            raise OwnerError("attempt_already_reserved")
        _move(c, "attempts", s, attempt, "pending", "dispatching")
        _move(c, "tasks", s, task, "ready", "claimed", "running")
        _move(c, "steps", s, step, "ready", "running")
        _move(c, "runs", s, s.run, "pending", "running")
        fence = c.execute(
            "UPDATE leases SET fencing_token=fencing_token+1, expires_at=?, "
            "owner_id='owner',version=version+1 WHERE project_id=? "
            "AND resource_type='attempt' AND resource_id=? RETURNING fencing_token",
            (_ts(now + ttl), s.project, attempt),
        ).fetchone()
        if not fence:
            raise OwnerError("attempt_lease_unavailable")
        c.execute("UPDATE attempts SET fencing_token=? WHERE attempt_id=?", (fence[0], attempt))
        job = c.execute(
            "UPDATE jobs SET state='dispatching', fencing_token=?,version=version+1 "
            "WHERE job_id=? AND project_id=? AND kind='owner_review' AND state='pending'",
            (fence[0], "dispatch:" + attempt, s.project),
        )
        if job.rowcount != 1:
            raise OwnerError("owner_job_unavailable")
        _event(c, s, attempt, "owner.dispatch.reserved", _ts(now))
        return fence[0]


def _fence(c, s: Selection, attempt, fence, now, *, expected="dispatching"):
    _bound(c, s)
    row = c.execute(
        """
       SELECT l.expires_at FROM attempts a
       JOIN leases l ON l.lease_id=a.lease_id AND l.fencing_token=a.fencing_token
       JOIN jobs j ON j.lease_id=l.lease_id AND j.fencing_token=l.fencing_token
       WHERE a.project_id=? AND a.attempt_id=? AND a.run_id=? AND a.state=?
         AND l.project_id=a.project_id AND l.owner_id='owner' AND l.resource_type='attempt'
         AND l.resource_id=a.attempt_id AND j.project_id=a.project_id AND j.kind='owner_review'
         AND j.job_id=? AND j.state=? AND a.fencing_token=?
    """,
        (s.project, attempt, s.run, expected, "dispatch:" + attempt, expected, fence),
    ).fetchone()
    if not row or datetime.fromisoformat(row[0]) <= now:
        raise OwnerError("owner_fence_lost_do_not_retry")


def unknown(store, s, fence, now):
    attempt = _ids(s.project, s.run)[2]
    with store.transaction(immediate=True) as c:
        _fence(c, s, attempt, fence, now)
        _move(c, "attempts", s, attempt, "dispatching", "unknown")
        c.execute(
            "UPDATE jobs SET state='unknown',version=version+1 WHERE job_id=?",
            ("dispatch:" + attempt,),
        )
        _event(c, s, attempt, "owner.dispatch.unknown", _ts(now))


def _cas(root: Path, project, attempt, sha, *, create=False):
    # Dedicated per-attempt CAS prevents a second run's metadata replacing the producer.
    if not _DIGEST.fullmatch(sha):
        raise OwnerError("invalid_artifact_digest")
    parent = root / ("cas-" + digest(encode([project, attempt])))
    if create:
        parent.mkdir(mode=0o700, exist_ok=True)
    owned_path(parent, directory=True, private=True)
    prefix = parent / sha[:2]
    if create:
        prefix.mkdir(mode=0o700, exist_ok=True)
    owned_path(prefix, directory=True, private=True)
    for name, limit in ((sha, 16384), (sha + ".json", 4096)):
        path = prefix / name
        if not create or path.exists() or path.is_symlink():
            owned_path(path, directory=False, private=True)
            info = path.lstat()
            if info.st_nlink != 1 or not 0 < info.st_size <= limit:
                raise OwnerError("invalid_private_artifact")
    return LocalArtifactStore(parent), parent, prefix


def _verify_receipt(s: Selection, native, data):
    profiles = {
        "codex": (
            "owner_codex_cli",
            "openai",
            "codex_cli",
            "review_pending",
            {"cli_version", "model_binding", "replayed"},
        ),
        "claude": (
            "operator_invoked",
            "anthropic",
            "claude-code",
            "succeeded",
            {"cli_version", "reason", "review_pending", "source_name_sha256"},
        ),
        "grok": (
            "owner_grok_xai_responses",
            "grok",
            "xai_responses",
            "review_pending",
            {"attempt"},
        ),
    }
    source, provider, adapter, state, extra = profiles[s.provider]
    fixed = {
        "schema": 1,
        "source": source,
        "provider": provider,
        "adapter": adapter,
        "model": s.model,
        "project_id": s.project,
        "run_key": s.run,
        "commit_sha": s.commit,
        "input_sha256": s.source_sha256,
        "state": state,
        "artifact_sha256": digest(data),
        "publish_authorized": False,
        "release_authorized": False,
    }
    if (
        not isinstance(native, dict)
        or set(native) != fixed.keys() | extra
        or any(type(native[k]) is not type(v) or native[k] != v for k, v in fixed.items())
    ):
        raise OwnerError("provider_receipt_not_bound")
    if not 0 < len(data) <= 16384:
        raise OwnerError("invalid_private_artifact")
    # Do not import historical private artifacts containing recognizable secrets into CAS.
    from mandor.provider_redaction import check_private_text

    check_private_text(data.decode("utf-8"))
    good = {
        "codex": lambda: (
            native["cli_version"] == "0.180.0"
            and native["model_binding"] == "requested_or_dated_provider_model"
            and type(native["replayed"]) is bool
        ),
        "claude": lambda: (
            native["cli_version"] == "2.1.358"
            and native["reason"] == "proposal_saved"
            and native["review_pending"] is True
            and native["source_name_sha256"] == digest(s.file.encode())
        ),
        "grok": lambda: type(native["attempt"]) is int and 1 <= native["attempt"] <= 100000,
    }
    if not good[s.provider]():
        raise OwnerError("invalid_native_evidence")


def complete(store, root, s: Selection, fence, native, data, *, observe_only=False):
    _verify_receipt(s, native, data)
    task, step, attempt, gate = _ids(s.project, s.run)
    sha = digest(data)
    with store.transaction(immediate=True) as c:
        expected = "unknown" if observe_only else "dispatching"
        _fence(c, s, attempt, fence, _now(), expected=expected)
        cas, parent, prefix = _cas(root, s.project, attempt, sha, create=True)
        ref = cas.put_bytes(
            data, media_type="text/plain", classification="restricted", producer_attempt_id=attempt
        )
        _sync(prefix)
        _sync(parent)
        _sync(root)
        if cas.get_bytes(ref.digest) != data:
            raise OwnerError("artifact_storage_mismatch")
        now = _now()
        _fence(c, s, attempt, fence, now, expected=expected)
        ts = _ts(now)
        if observe_only:
            _move(c, "attempts", s, attempt, "unknown", "reconciling", "succeeded")
        else:
            _move(c, "attempts", s, attempt, "dispatching", "dispatched", "running", "succeeded")
        _move(c, "steps", s, step, "running", "succeeded")
        _move(c, "tasks", s, task, "running", "review")
        # The run is deliberately not terminal: human decision is a separate gate.
        c.execute(
            "UPDATE jobs SET state='succeeded', version=version+1 WHERE job_id=?",
            ("dispatch:" + attempt,),
        )
        c.execute(
            "INSERT OR IGNORE INTO artifacts(artifact_id,project_id,digest,size_bytes,"
            "media_type,backend,uri,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                "artifact-" + digest(encode([s.project, sha])),
                s.project,
                sha,
                len(data),
                "text/plain",
                "local-cas",
                ref.uri,
                ts,
            ),
        )
        c.execute(
            "INSERT INTO gates(gate_id,project_id,run_id,step_id,kind,required_role,"
            "state,required_artifacts_json) VALUES(?,?,?,?,'human-review','reviewer','waiting',?)",
            (gate, s.project, s.run, step, json.dumps([sha])),
        )
        c.execute(
            "UPDATE owner_task_intents SET native_receipt=?,receipt_sha=?,artifact_sha=? WHERE run=?",
            (encode(native).decode(), digest(encode(native)), sha, s.run),
        )
        _event(c, s, attempt, "owner.artifact.review_pending", ts)


def _snapshot(c, root: Path, project, run):
    task, step, attempt, gate = _ids(project, run)
    row = c.execute(
        """
        SELECT i.*,t.state AS task_state,r.state AS run_state,s.state AS step_state,
               a.state AS attempt_state,g.state AS gate_state,g.required_artifacts_json,
               l.expires_at,j.state AS job_state,ar.digest AS registered_digest,ar.size_bytes AS registered_size,
               ar.uri AS registered_uri,ar.backend AS registered_backend,ar.media_type AS registered_media
        FROM owner_task_intents i JOIN runs r ON r.project_id=i.project AND r.run_id=i.run
        JOIN tasks t ON t.project_id=r.project_id AND t.task_id=r.task_id
        JOIN steps s ON s.project_id=i.project AND s.run_id=r.run_id AND s.step_id=?
        JOIN attempts a ON a.project_id=i.project AND a.run_id=r.run_id AND a.step_id=s.step_id AND a.attempt_id=?
        JOIN jobs j ON j.project_id=i.project AND j.job_id=? AND j.kind='owner_review'
        JOIN leases l ON l.project_id=i.project AND l.resource_id=a.attempt_id AND l.lease_id=a.lease_id
        LEFT JOIN gates g ON g.project_id=i.project AND g.run_id=r.run_id AND g.gate_id=?
        LEFT JOIN artifacts ar ON ar.project_id=i.project AND ar.digest=i.artifact_sha
        WHERE i.project=? AND i.run=? AND t.task_id=?
    """,
        (step, attempt, "dispatch:" + attempt, gate, project, run, task),
    ).fetchone()
    if row is None:
        raise OwnerError("canonical_task_not_found")
    selection = Selection(**json.loads(row["selection"]))
    if selection.binding != row["bound_hash"] or (selection.project, selection.run) != (
        project,
        run,
    ):
        raise OwnerError("stored_pins_changed")
    st = row["attempt_state"]
    if st == "succeeded":
        if (
            not row["artifact_sha"]
            or not _DIGEST.fullmatch(row["artifact_sha"])
            or row["registered_digest"] != row["artifact_sha"]
            or row["task_state"] != "review"
            or row["run_state"] != "running"
            or row["step_state"] != "succeeded"
            or row["gate_state"] != "waiting"
            or row["job_state"] != "succeeded"
            or json.loads(row["required_artifacts_json"]) != [row["artifact_sha"]]
        ):
            raise OwnerError("incomplete_canonical_result")
        native = json.loads(row["native_receipt"])
        if digest(encode(native)) != row["receipt_sha"]:
            raise OwnerError("native_receipt_drift")
        cas, _, _ = _cas(root, project, attempt, row["artifact_sha"])
        ref = cas.get_metadata(row["artifact_sha"])
        data = cas.get_bytes(ref.digest)
        if (
            ref.producer_attempt_id != attempt
            or ref.size_bytes != len(data)
            or row["registered_size"] != ref.size_bytes
            or row["registered_uri"] != ref.uri
            or row["registered_media"] != ref.media_type
            or row["registered_backend"] != "local-cas"
        ):
            raise OwnerError("artifact_metadata_drift")
        _verify_receipt(selection, native, data)
    else:
        native, data = None, None
        if row["artifact_sha"] or row["gate_state"] or row["native_receipt"]:
            raise OwnerError("contradictory_canonical_result")
    expired = st == "dispatching" and datetime.fromisoformat(row["expires_at"]) <= _now()
    result = {
        "schema": 1,
        "source": "mandor_canonical_owner_task",
        "project_id": project,
        "task_id": task,
        "run_id": run,
        "step_id": step,
        "attempt_id": attempt,
        "provider": selection.provider,
        "model": selection.model,
        "commit_sha": selection.commit,
        "input_sha256": selection.source_sha256,
        "plugin_revision": selection.plugin_revision,
        "task_state": row["task_state"],
        "run_state": row["run_state"],
        "step_state": row["step_state"],
        "attempt_state": st,
        "gate_state": row["gate_state"],
        "artifact_sha256": row["artifact_sha"],
        "receipt_sha256": row["receipt_sha"],
        "recovery": (
            "unknown_observe_only"
            if expired or st == "unknown"
            else "in_flight_observe_only"
            if st == "dispatching"
            else "none"
        ),
        "decision": "HOLD",
        "publish_authorized": False,
        "release_authorized": False,
    }
    return result, native, data


def read_status(state_dir: Path, project: str, run: str) -> dict:
    with _store(state_dir) as store, store.transaction() as c:
        return _snapshot(c, state_dir, project, run)[0]


def export_review(state_dir: Path, project: str, run: str) -> tuple[dict, bytes]:
    with _store(state_dir) as store, store.transaction() as c:
        _, native, data = _snapshot(c, state_dir, project, run)
    if native is None or data is None:
        raise OwnerError("no_reviewable_artifact")
    return native, data


def reconcile(root: Path, s: Selection, native, data):
    """Recover only a matching already persisted native result; never starts a provider."""
    _verify_receipt(s, native, data)
    _, _, attempt, _ = _ids(s.project, s.run)
    with _store(root, write=True) as store:
        with store.transaction(immediate=True) as c:
            _bound(c, s)
            row = c.execute(
                "SELECT a.state,l.expires_at FROM attempts a JOIN leases l ON l.lease_id=a.lease_id "
                "WHERE a.project_id=? AND a.attempt_id=? AND l.fencing_token=a.fencing_token",
                (s.project, attempt),
            ).fetchone()
            if row is None:
                raise OwnerError("reconciliation_lease_unavailable")
            if row[0] == "succeeded":
                return _snapshot(c, root, s.project, s.run)[0]
            now = _now()
            if row[0] not in {"unknown", "dispatching"} or (
                row[0] == "dispatching" and datetime.fromisoformat(row[1]) > now
            ):
                raise OwnerError("not_reconcilable_now")
            # No dispatch transition or launcher is reachable here. Acquire only an observation fence.
            if row[0] == "dispatching":
                _move(c, "attempts", s, attempt, "dispatching", "unknown")
            fence = c.execute(
                "UPDATE leases SET fencing_token=fencing_token+1,expires_at=?,version=version+1 "
                "WHERE project_id=? AND resource_type='attempt' AND resource_id=? RETURNING fencing_token",
                (_ts(now + timedelta(minutes=1)), s.project, attempt),
            ).fetchone()[0]
            c.execute("UPDATE attempts SET fencing_token=? WHERE attempt_id=?", (fence, attempt))
            c.execute(
                "UPDATE jobs SET state='unknown',fencing_token=?,version=version+1 WHERE job_id=?",
                (fence, "dispatch:" + attempt),
            )
        complete(store, root, s, fence, native, data, observe_only=True)
    return read_status(root, s.project, s.run)


def bound_status(root: Path, selection: Selection) -> dict:
    """Idempotent execute must never present an old result for different approved pins."""
    with _store(root) as store, store.transaction() as c:
        _bound(c, selection)
        return _snapshot(c, root, selection.project, selection.run)[0]


def observe_after_restart(root: Path, s: Selection) -> dict:
    """Fence an expired dispatch as UNKNOWN without interpreting missing bytes as a failure."""
    attempt = _ids(s.project, s.run)[2]
    with _store(root, write=True) as store, store.transaction(immediate=True) as c:
        _bound(c, s)
        row = c.execute(
            "SELECT a.state,l.expires_at,l.fencing_token FROM attempts a JOIN leases l "
            "ON a.lease_id=l.lease_id AND a.fencing_token=l.fencing_token "
            "WHERE a.project_id=? AND a.attempt_id=? AND l.resource_id=a.attempt_id "
            "AND l.project_id=a.project_id AND l.resource_type='attempt'",
            (s.project, attempt),
        ).fetchone()
        if row is None:
            raise OwnerError("reconciliation_lease_unavailable")
        if row[0] == "dispatching" and datetime.fromisoformat(row[1]) <= _now():
            _move(c, "attempts", s, attempt, "dispatching", "unknown")
            changed = c.execute(
                "UPDATE jobs SET state='unknown',version=version+1 WHERE project_id=? AND job_id=? "
                "AND kind='owner_review' AND state='dispatching' AND fencing_token=?",
                (s.project, "dispatch:" + attempt, row[2]),
            )
            if changed.rowcount != 1:
                raise OwnerError("reconciliation_fence_lost")
            _event(c, s, attempt, "owner.dispatch.unknown", _ts(_now()))
        return _snapshot(c, root, s.project, s.run)[0]
