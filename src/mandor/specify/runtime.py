"""Project-authorized, restartable simulation of read-only phases and manual gates."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Self

from mandor.plugins import PluginPrincipal, PluginRegistry
from mandor.project_access import AccessDeniedError, ProjectAccessController

from .codec import SpecifyError, canonical, reject
from .definition import _COMMANDS, _MODE, _VERSION, ImportedWorkflow, identifier, import_workflow

_MAGIC = 0x4D535731  # MSW1: dedicated preview database, never the application database
_SCHEMA = (
    """CREATE TABLE definitions (
        project TEXT NOT NULL, workflow TEXT NOT NULL, version TEXT NOT NULL, source TEXT NOT NULL,
        plan TEXT NOT NULL, plan_digest TEXT NOT NULL,
        PRIMARY KEY(project,workflow,version))""",
    """CREATE TABLE runs (
        project TEXT NOT NULL, run TEXT NOT NULL, workflow TEXT NOT NULL, version TEXT NOT NULL,
        config TEXT NOT NULL, actor TEXT NOT NULL, plugin_revision INTEGER NOT NULL,
        revision INTEGER NOT NULL CHECK(revision>=1), states TEXT NOT NULL,
        PRIMARY KEY(project,run), FOREIGN KEY(project,workflow,version)
        REFERENCES definitions(project,workflow,version))""",
    """CREATE TABLE verdicts (
        project TEXT NOT NULL, run TEXT NOT NULL, request_key TEXT NOT NULL, request TEXT NOT NULL,
        reviewer TEXT NOT NULL, gate TEXT NOT NULL, verdict TEXT NOT NULL,
        revision INTEGER NOT NULL, states TEXT NOT NULL, PRIMARY KEY(project,run,request_key),
        FOREIGN KEY(project,run) REFERENCES runs(project,run))""",
)
_END = {"phase": {"SIMULATED"}, "gate": {"APPROVED"}, "slot": {"SKIPPED"}, "check": {"PASSED"}}
_ACTIONS = {"phase": _COMMANDS, "gate": {"human-review"}, "slot": {"unfilled"},
            "check": {"fixture-ok", "fixture-denied"}}
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _projection(row: sqlite3.Row) -> list[dict]:
    if not _DIGEST.fullmatch(row["source"]) or _digest(row["plan"]) != row["plan_digest"]:
        reject("damaged_snapshot")
    if not _VERSION.fullmatch(row["version"]):
        reject("damaged_snapshot")
    identifier(row["workflow"])
    identifier(row["config"])
    plan = json.loads(row["plan"])
    names = []
    if type(plan) is not list or not 1 <= len(plan) <= 32:
        reject("damaged_snapshot")
    for item in plan:
        if type(item) is not dict or set(item) != {"id", "kind", "action", "depends_on"}:
            reject("damaged_snapshot")
        name = identifier(item["id"])
        kind, deps = item["kind"], item["depends_on"]
        if (name in names or kind not in _ACTIONS or item["action"] not in _ACTIONS[kind]
                or type(deps) is not list or len(set(deps)) != len(deps)
                or any(d not in names for d in deps)):
            reject("damaged_snapshot")
        names.append(name)
    return plan


def _advance(plan: list[dict], states: list[str]) -> None:
    """Only finite local records; never invoke command strings or use declared integrations."""
    for i, (step, state) in enumerate(zip(plan, states, strict=True)):
        if state != "PENDING":
            continue
        kind = step["kind"]
        if kind == "gate":
            states[i] = "PAUSED"
            return
        if kind == "check" and step["action"] == "fixture-denied":
            states[i:] = ["FAILED"] + ["NOT_RUN"] * (len(plan) - i - 1)
            return
        states[i] = {"phase": "SIMULATED", "slot": "SKIPPED", "check": "PASSED"}[kind]


def _report(row: sqlite3.Row, *, receipt: sqlite3.Row | None = None) -> dict:
    plan = _projection(row)
    record = row if receipt is None else receipt
    states, revision = json.loads(record["states"]), record["revision"]
    if (type(states) is not list or len(states) != len(plan)
            or type(revision) is not int or not 1 <= revision <= len(plan) + 1):
        reject("damaged_snapshot")
    result, cursor = "COMPLETED", None
    for step, state in zip(plan, states, strict=True):
        kind, action = step["kind"], step["action"]
        if result != "COMPLETED":
            if state != ("PENDING" if result == "PAUSED" else "NOT_RUN"):
                reject("damaged_snapshot")
        elif kind == "gate" and state in {"PAUSED", "REJECTED"}:
            result = state
            cursor = step["id"] if state == "PAUSED" else None
        elif kind == "check" and action == "fixture-denied" and state == "FAILED":
            result = state
        elif state not in _END[kind] or (kind == "check" and action != "fixture-ok"):
            reject("damaged_snapshot")
    return {"schema_version": 1, "project_id": row["project"], "run_id": row["run"],
            "workflow_id": row["workflow"], "version": row["version"], "fingerprint": row["source"],
            "config_revision_id": row["config"], "plugin_revision": row["plugin_revision"],
            "revision": revision, "state": result, "current_step": cursor,
            "steps": [{**step, "state": state} for step, state in zip(plan, states, strict=True)],
            **_MODE}


class SpecifyWorkflows:
    """Trusted host owns paths, principals and registry. Input never selects any of them."""

    def __init__(self, path: str | Path, *, registry: PluginRegistry,
                 access: ProjectAccessController, read_only: bool = False) -> None:
        self._path = str(path)
        self._registry = registry
        self._access = access
        self._read_only = read_only
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _connection_for(self, write: bool) -> sqlite3.Connection:
        if write and self._read_only:
            reject("read_only")
        if self._connection is None:
            if self._path == ":memory:":
                if self._read_only:
                    reject("store_unavailable")
                target = ":memory:"
                uri = False
            else:
                path = Path(self._path)
                # Caller chooses a trusted directory. Never initialize or chmod a foreign store.
                if write:
                    try:
                        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        pass
                    else:
                        os.close(fd)
                info = path.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                        or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
                    reject("untrusted_store")
                mode = "ro" if self._read_only else "rw"
                target = path.resolve(strict=True).as_uri() + "?mode=" + mode
                uri = True
            self._connection = sqlite3.connect(target, uri=uri, timeout=2, isolation_level=None)
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA trusted_schema=OFF")
            self._connection.execute("PRAGMA foreign_keys=ON")
        return self._connection

    @contextmanager
    def _atomic(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            db = self._connection_for(write)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                magic = db.execute("PRAGMA application_id").fetchone()[0]
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if write and magic == 0 and version == 0 and not db.execute(
                    "SELECT 1 FROM sqlite_schema LIMIT 1"
                ).fetchone():
                    for sql in _SCHEMA:
                        db.execute(sql)
                    db.execute(f"PRAGMA application_id={_MAGIC}")
                    db.execute("PRAGMA user_version=1")
                elif magic != _MAGIC or version != 1:
                    reject("wrong_store")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
        except (sqlite3.Error, OSError, RecursionError, TypeError, KeyError,
                json.JSONDecodeError, UnicodeError):
            raise SpecifyError("store_unavailable") from None

    def _permit(self, who: PluginPrincipal, project: str, action: str) -> int:
        binding = self._registry.require(who, project, "specify", "preview")
        try:
            self._access.authorize(who.project_id, actor_id=who.actor_id, role=who.role,
                                   action=action, target_project_id=project)
        except AccessDeniedError:
            raise SpecifyError("access_denied") from None
        return binding.revision

    @staticmethod
    def _row(db: sqlite3.Connection, project: str, run_id: str, binding: int) -> sqlite3.Row:
        row = db.execute(
            """SELECT r.*, d.source, d.plan, d.plan_digest FROM runs r JOIN definitions d
            ON r.project=d.project AND r.workflow=d.workflow AND r.version=d.version
            WHERE r.project=? AND r.run=?""", (project, run_id),
        ).fetchone()
        if row is None:
            reject("unknown_run")
        if row["plugin_revision"] != binding:
            reject("binding_changed")
        return row

    def inspect(self, who: PluginPrincipal, project_id: str,
                read: Callable[[], bytes | str]) -> ImportedWorkflow:
        initial = self._permit(who, project_id, "read")
        result = import_workflow(read())
        if self._permit(who, project_id, "read") != initial:
            reject("binding_changed")
        return result

    def start(self, who: PluginPrincipal, project_id: str, run_id: str, *,
              config_revision_id: str, read: Callable[[], bytes | str]) -> dict:
        bind = self._permit(who, project_id, "run")
        if self._read_only:
            reject("read_only")
        identifier(run_id)
        identifier(config_revision_id)
        workflow = import_workflow(read())
        # Reading host input may block; do not use an old binding after disable/reconfigure.
        if self._permit(who, project_id, "run") != bind:
            reject("binding_changed")
        plan = [s.status() for s in workflow.steps]
        encoded = canonical(plan)
        with self._atomic(write=True) as db:
            prior = db.execute(
                "SELECT source FROM definitions WHERE project=? AND workflow=? AND version=?",
                (project_id, workflow.workflow_id, workflow.version),
            ).fetchone()
            if prior and prior["source"] != workflow.fingerprint:
                reject("version_conflict")
            if not prior:
                db.execute("INSERT INTO definitions VALUES(?,?,?,?,?,?)", (
                    project_id, workflow.workflow_id, workflow.version, workflow.fingerprint,
                    encoded, _digest(encoded)))
            earlier = db.execute("SELECT 1 FROM runs WHERE project=? AND run=?", (project_id, run_id))
            if earlier.fetchone():
                row = self._row(db, project_id, run_id, bind)
                if (row["source"] != workflow.fingerprint or row["actor"] != who.actor_id
                        or row["config"] != config_revision_id):
                    reject("run_conflict")
                return _report(row)
            states = ["PENDING"] * len(plan)
            _advance(plan, states)
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?)", (
                project_id, run_id, workflow.workflow_id, workflow.version, config_revision_id,
                who.actor_id, bind, 1, canonical(states)))
            return _report(self._row(db, project_id, run_id, bind))

    def status(self, who: PluginPrincipal, project_id: str, run_id: str) -> dict:
        bind = self._permit(who, project_id, "read")
        identifier(run_id)
        with self._atomic() as db:
            return _report(self._row(db, project_id, run_id, bind))

    def review(self, who: PluginPrincipal, project_id: str, run_id: str, *, gate_id: str,
               expected_revision: int, fingerprint: str, verdict: str, request_key: str) -> dict:
        bind = self._permit(who, project_id, "review")
        identifier(run_id)
        identifier(gate_id)
        identifier(request_key)
        if (type(fingerprint) is not str or not _DIGEST.fullmatch(fingerprint)
                or type(expected_revision) is not int or not 1 <= expected_revision <= 32
                or type(verdict) is not str or verdict not in {"approve", "reject"}):
            reject("invalid_verdict")
        request = _digest(canonical([who.actor_id, gate_id, expected_revision, fingerprint, verdict]))
        with self._atomic(write=True) as db:
            if self._permit(who, project_id, "review") != bind:
                reject("binding_changed")
            row = self._row(db, project_id, run_id, bind)
            if who.actor_id == row["actor"]:
                reject("independent_reviewer_required")
            receipt = db.execute(
                "SELECT * FROM verdicts WHERE project=? AND run=? AND request_key=?",
                (project_id, run_id, request_key),
            ).fetchone()
            if receipt:
                if receipt["request"] != request:
                    reject("idempotency_conflict")
                return _report(row, receipt=receipt)
            status = _report(row)
            if (status["fingerprint"] != fingerprint or status["revision"] != expected_revision
                    or status["state"] != "PAUSED" or status["current_step"] != gate_id):
                reject("stale_gate")
            states = [step["state"] for step in status["steps"]]
            plan = _projection(row)
            i = next(n for n, step in enumerate(plan) if step["id"] == gate_id)
            if verdict == "reject":
                states[i:] = ["REJECTED"] + ["NOT_RUN"] * (len(plan) - i - 1)
            else:
                states[i] = "APPROVED"
                _advance(plan, states)
            rev, body = expected_revision + 1, canonical(states)
            db.execute("UPDATE runs SET revision=?,states=? WHERE project=? AND run=?",
                       (rev, body, project_id, run_id))
            db.execute("INSERT INTO verdicts VALUES(?,?,?,?,?,?,?,?,?)",
                       (project_id, run_id, request_key, request, who.actor_id, gate_id, verdict,
                        rev, body))
            return _report(self._row(db, project_id, run_id, bind))
