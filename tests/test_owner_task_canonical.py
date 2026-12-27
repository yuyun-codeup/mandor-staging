"""Canonical scheduler persistence and operator-only execution; no real provider calls."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest

from mandor import owner_task as t
from mandor.dispatch_queue import SQLiteDispatchQueue
from mandor.domain.errors import DomainError


@pytest.fixture
def scene(tmp_path):
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    sel = t.Selection(
        "project-one",
        "run-one",
        "codex",
        "gpt-5",
        "b" * 40,
        "c" * 64,
        "tiny.py",
        2,
        "d" * 64,
        "e" * 64,
        "f" * 64,
    )
    return root, sel


def receipt(sel, data):
    return {
        "schema": 1,
        "source": "owner_codex_cli",
        "provider": "openai",
        "adapter": "codex_cli",
        "cli_version": "0.180.0",
        "model": sel.model,
        "model_binding": "requested_or_dated_provider_model",
        "project_id": sel.project,
        "run_key": sel.run,
        "commit_sha": sel.commit,
        "input_sha256": sel.source_sha256,
        "state": "review_pending",
        "artifact_sha256": hashlib.sha256(data).hexdigest(),
        "replayed": True,
        "publish_authorized": False,
        "release_authorized": False,
    }


def test_real_graph_reopen_dedup_and_cas(scene):
    root, sel = scene
    first = t.enqueue(root, sel)
    assert first == t.enqueue(root, sel)
    assert first["attempt_state"] == "pending" and not first["artifact_sha256"]
    assert not first["gate_state"] and not first["release_authorized"]
    _, _, attempt, _ = t._ids(sel.project, sel.run)
    data = b"private model review not a command"
    body = receipt(sel, data)
    with t._store(root, write=True) as store:
        fake = SQLiteDispatchQueue(store, project_id=sel.project, owner_id="fake-worker")
        assert not fake.claim(limit=1, now=t._now(), ttl=timedelta(seconds=4))
        fence = t.claim(store, sel, now=t._now())
        t.complete(store, root, sel, fence, body, data)
    result = t.read_status(root, sel.project, sel.run)
    assert result["task_state"] == "review" and result["run_state"] == "running"
    assert result["step_state"] == result["attempt_state"] == "succeeded"
    assert result["gate_state"] == "waiting" and result["decision"] == "HOLD"
    assert result["receipt_sha256"] == t.digest(t.encode(body))
    assert t.export_review(root, sel.project, sel.run) == (body, data)
    assert data.decode() not in json.dumps(result)
    with t._store(root) as store, store.transaction() as c:
        assert c.execute("SELECT COUNT(*) FROM audit_records").fetchone()[0] == 3
        assert c.execute("SELECT COUNT(*) FROM outbox_events").fetchone()[0] == 3
        assert not c.execute("SELECT 1 FROM publish_operations").fetchone()
    sha = result["artifact_sha256"]
    cas = root / ("cas-" + t.digest(t.encode([sel.project, attempt]))) / sha[:2] / sha
    cas.write_bytes(b"changed")
    with pytest.raises((DomainError, t.OwnerError)):
        t.read_status(root, sel.project, sel.run)


def test_competing_claims_exactly_one_and_no_relaunch_after_unknown(scene):
    root, sel = scene
    t.enqueue(root, sel)

    def take():
        try:
            with t._store(root, write=True) as store:
                return t.claim(store, sel, now=t._now())
        except t.OwnerError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        wins = [v for v in pool.map(lambda _: take(), range(4)) if v is not None]
    assert len(wins) == 1
    with t._store(root, write=True) as store:
        t.unknown(store, sel, wins[0], t._now())
    assert t.read_status(root, sel.project, sel.run)["recovery"] == "unknown_observe_only"
    assert take() is None
    data = b"durable native result already present"
    assert t.reconcile(root, sel, receipt(sel, data), data)["gate_state"] == "waiting"
    assert take() is None


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("provider", "grok"),
        ("commit", "e" * 40),
        ("source_sha256", "a" * 64),
        ("plugin_revision", 3),
        ("registry_identity", "8" * 64),
        ("checkout_identity", "2" * 64),
        ("credential_binding", "4" * 64),
    ],
)
def test_changed_scope_cannot_reserve_or_enqueue(scene, field, changed):
    root, sel = scene
    t.enqueue(root, sel)
    different = replace(
        sel, **({field: changed, "model": "grok-4"} if field == "provider" else {field: changed})
    )
    with pytest.raises(t.OwnerError):
        t.enqueue(root, different)
    with t._store(root, write=True) as store, pytest.raises(t.OwnerError):
        t.claim(store, different, now=t._now())
    assert t.read_status(root, sel.project, sel.run)["attempt_state"] == "pending"


def test_expired_lease_does_not_write_terminal_rows_or_redispatch(scene):
    root, sel = scene
    t.enqueue(root, sel)
    data = b"result"
    with t._store(root, write=True) as store:
        fence = t.claim(store, sel, now=t._now() - timedelta(minutes=20))
        with pytest.raises(t.OwnerError, match="fence_lost"):
            t.complete(store, root, sel, fence, receipt(sel, data), data)
        with pytest.raises(t.OwnerError):
            t.claim(store, sel, now=t._now())
    assert not list(root.glob("cas-*"))
    assert t.read_status(root, sel.project, sel.run)["recovery"] == "unknown_observe_only"
    assert t.reconcile(root, sel, receipt(sel, data), data)["artifact_sha256"] == t.digest(data)


def test_graph_enqueue_rollback_on_injected_outbox_error(scene):
    root, sel = scene
    with t._store(root, create=True) as store, store.transaction(immediate=True) as c:
        c.execute(
            "CREATE TRIGGER fail_outbox BEFORE INSERT ON outbox_events BEGIN "
            "SELECT RAISE(ABORT,'fixture'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        t.enqueue(root, sel)
    with t._store(root) as store, store.transaction() as c:
        for table in (
            "tasks",
            "runs",
            "steps",
            "attempts",
            "jobs",
            "leases",
            "audit_records",
            "owner_task_intents",
        ):
            assert not c.execute(f"SELECT 1 FROM {table}").fetchone()


def test_private_store_rejects_foreign_project_and_symlink(scene, tmp_path):
    root, sel = scene
    t.enqueue(root, sel)
    with pytest.raises(t.OwnerError):
        t.read_status(root, "foreign", sel.run)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        t.read_status(alias, sel.project, sel.run)
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    (other / "owner.sqlite").write_bytes(b"foreign data")
    os.chmod(other / "owner.sqlite", 0o600)
    with pytest.raises((sqlite3.DatabaseError, t.OwnerError)):
        t.enqueue(other, sel)
    assert (other / "owner.sqlite").read_bytes() == b"foreign data"


def test_sealed_desk_projects_one_real_run_no_private_bindings(scene, tmp_path):
    from mandor.dashboard.model import Dashboard
    from mandor.owner_task_desk import seal
    from mandor.project_access import Role

    root, s = scene
    t.enqueue(root, s)
    t.enqueue(root, replace(s, project="different-project", run="different-run"))
    body = b"private body not to copy to desk"
    with t._store(root, write=True) as store:
        fence = t.claim(store, s, now=t._now())
        t.complete(store, root, s, fence, receipt(s, body), body)
    dest = tmp_path / "visible.sqlite"
    report = seal(root, s.project, s.run, dest)
    assert report["attempt_state"] == "succeeded" and dest.stat().st_mode & 0o777 == 0o400
    desk = Dashboard(dest, s.project, Role.AUDITOR, b"x" * 32).overview()
    counts = {row["id"]: row["count"] for row in desk["views"]}
    assert counts["runs"] == counts["attempts"] == 1
    raw = dest.read_bytes()
    for excluded in (body, s.credential_binding.encode(), b"different-run", b"owner_task_intents"):
        assert excluded not in raw
    with pytest.raises(t.OwnerError, match="already_exists"):
        seal(root, s.project, s.run, dest)


def test_restarted_uncertain_dispatch_without_native_bytes_is_persisted_unknown(scene):
    root, s = scene
    t.enqueue(root, s)
    with t._store(root, write=True) as store:
        fence = t.claim(store, s, now=t._now() - timedelta(minutes=20))
    status = t.observe_after_restart(root, s)
    assert status["attempt_state"] == "unknown" and status["recovery"] == "unknown_observe_only"
    assert t.observe_after_restart(root, s) == status
    assert not status["artifact_sha256"]
    with t._store(root, write=True) as store:
        with pytest.raises(t.OwnerError):
            t.claim(store, s, now=t._now())
        with pytest.raises(t.OwnerError):
            t.complete(store, root, s, fence, receipt(s, b"late"), b"late")
