"""Closed, single-run SQLite export for the operator rehearsal (no provider imports)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import PurePosixPath

from mandor import owner_task as tasks
from mandor.storage.sqlite import MIGRATIONS

TABLES = (
    "projects", "tasks", "runs", "steps", "leases", "attempts", "jobs", "artifacts",
    "gates", "owner_task_intents", "audit_records", "outbox_events",
)
EVENTS = {"owner.dispatch.reserved", "owner.artifact.review_pending"}
CANDIDATE = re.compile(r"[0-9a-f]{40}")
CHECKSUM = re.compile(r"[0-9a-f]{64}")


def _need(ok):
    if not ok:
        raise ValueError("unexpected or unbound owner graph")


def validate_run(rows, project, run, commit, artifact, status, data):
    task, step, attempt, gate = tasks._ids(project, run)
    _need(status["commit_sha"] == commit and status["artifact_sha256"] == artifact
          and tasks.digest(data) == artifact and status["decision"] == "HOLD"
          and status["attempt_state"] == "succeeded" and not status["publish_authorized"])
    s = tasks.Selection(**json.loads(rows["owner_task_intents"][0]["selection"]))
    intent = rows["owner_task_intents"][0]
    _need(intent["selection"] == tasks.encode(vars(s)).decode()
          and intent["native_receipt"] == tasks.encode(json.loads(intent["native_receipt"])).decode())
    file = PurePosixPath(s.file)
    _need(not file.is_absolute() and str(file) == s.file and all(
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", p) for p in file.parts))
    lease = "lease:attempt:" + attempt
    job = "dispatch:" + attempt
    profile = tasks._PROFILES[s.provider]
    expected = {
        "projects": {"project_id": project, "name": project},
        "tasks": {"task_id": task, "title": "Owner sandbox code review", "state": "review"},
        "runs": {"run_id": run, "task_id": task, "workflow_id": "owner-code-review",
                 "workflow_version": "1", "engine_id": "builtin", "engine_version": "1",
                 "config_revision_id": f"{profile}:{s.plugin_revision}", "state": "running"},
        "steps": {"step_id": step, "run_id": run, "kind": "owner-code-review", "role": "worker",
                  "state": "succeeded"},
        "leases": {"lease_id": lease, "resource_type": "attempt", "resource_id": attempt, "owner_id": "owner"},
        "attempts": {"attempt_id": attempt, "run_id": run, "step_id": step, "runner_id": profile,
                     "actor_id": "owner", "idempotency_key": run, "state": "succeeded",
                     "lease_id": lease, "external_handle": None},
        "jobs": {"job_id": job, "kind": "owner_review", "state": "succeeded", "lease_id": lease},
        "artifacts": {"artifact_id": "artifact-" + tasks.digest(tasks.encode([project, artifact])),
                      "digest": artifact, "size_bytes": len(data), "media_type": "text/plain",
                      "backend": "local-cas", "uri": "artifact://sha256/" + artifact},
        "gates": {"gate_id": gate, "run_id": run, "step_id": step, "kind": "human-review",
                  "required_role": "reviewer", "state": "waiting", "reviewer_actor_id": None},
        "owner_task_intents": {"project": project, "run": run, "bound_hash": s.binding,
                               "artifact_sha": artifact, "receipt_sha": status["receipt_sha256"]},
    }
    for table, fields in expected.items():
        row = rows[table][0]
        if "project_id" in row:
            _need(row["project_id"] == project)
        _need(all(row[k] == v for k, v in fields.items()))
    _need(rows["gates"][0]["required_artifacts_json"] == json.dumps([artifact]))
    fence = rows["leases"][0]["fencing_token"]
    _need(type(fence) is int and fence > 0 and fence == rows["attempts"][0]["fencing_token"]
          and fence == rows["jobs"][0]["fencing_token"])
    queue = {"attempt_id": attempt, "job_id": job, "runner_id": profile, "idempotency_key": run}
    body = {"run_id": run, "attempt_id": attempt, "provider": s.provider, "publish_authorized": False}
    sets = []
    for table, labelcol, idcol, scheduled, prefix in (
        ("outbox_events", "event_type", "event_id", "attempt.dispatch.queued", "outbox"),
        ("audit_records", "action", "audit_id", "attempt.scheduled", "audit"),
    ):
        labels = set()
        for row in rows[table]:
            label = row[labelcol]
            _need(row["project_id"] == project and label not in labels)
            if table == "audit_records":
                _need(row["actor_id"] == "owner")
            else:
                _need(row["published_at"] is None and row["attempts"] == 0)
            labels.add(label)
            target = job if label == scheduled else attempt + ":" + label
            _need(row[idcol] == f"{prefix}:{target}"
                  and row["payload_json"] == json.dumps(queue if label == scheduled else body, sort_keys=True))
        _need(scheduled in labels)
        labels.remove(scheduled)
        _need(labels in (EVENTS, EVENTS | {"owner.dispatch.unknown"}))
        sets.append(labels)
    _need(sets[0] == sets[1])
    for group in rows.values():
        for row in group:
            for key, value in row.items():
                if key in {"version", "fencing_token", "attempts", "size_bytes"}:
                    _need(type(value) is int and (1 if key in {"version", "fencing_token"} else 0) <= value <= 2**53 - 1)
                if key.endswith("_at") and value is not None:
                    _need(isinstance(value, str) and re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value
                    ) and datetime.fromisoformat(value).tzinfo)


def schema(connection):
    return [tuple(r) for r in connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
        "ORDER BY type,name"
    )]


def graph(con, root, pins, expected_schema):
    project, run, commit, artifact = pins
    _need(schema(con) == expected_schema)
    _need(tuple(con.execute("PRAGMA quick_check(1)").fetchone()) == ("ok",))
    _need([r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")]
          == [version for version, _ in MIGRATIONS])
    _need(not con.execute("PRAGMA foreign_key_check").fetchone())
    names = {r[1] for r in expected_schema if r[0] == "table"}
    _need(set(TABLES) <= names)
    for t in names - set(TABLES) - {"schema_migrations"}:
        _need(not con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone())
    rows = {}
    for t in TABLES:
        maximum = 4 if t in ("audit_records", "outbox_events") else 1
        group = [dict(row) for row in con.execute(f"SELECT * FROM {t} ORDER BY 1 LIMIT {maximum+1}")]
        _need(1 <= len(group) <= maximum)
        if t == "owner_task_intents":
            allowed = {"project", "run", "selection", "bound_hash", "native_receipt", "receipt_sha", "artifact_sha"}
            _need(set(group[0]) in (allowed, allowed | {"native_slot"}))
            if "native_slot" in group[0]:
                # A claim nonce is transient execution custody, not historical evidence.
                slot = group[0]["native_slot"]
                _need(slot is None or isinstance(slot, str) and len(slot) <= 128)
                group[0]["native_slot"] = None
        rows[t] = group
    status, native, data = tasks._snapshot(con, root, project, run)
    _need(native is not None and data is not None)
    validate_run(rows, project, run, commit, artifact, status, data)
    return rows, status, data


def import_rows(connection, rows):
    for table in TABLES:
        for row in rows[table]:
            keys = ",".join(row)
            placeholders = ",".join("?" for _ in row)
            connection.execute(f"INSERT INTO {table} ({keys}) VALUES ({placeholders})", tuple(row.values()))
