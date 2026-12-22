"""Scope, durable pinned records, replay, gate decisions and sterile fixture E2E."""

from __future__ import annotations

import json
import socket
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from mandor.plugins import PluginError, PluginPrincipal, PluginRegistry
from mandor.plugins.catalog import catalog_manifest
from mandor.project_access import ProjectAccessController, Role
from mandor.specify import SpecifyError, import_workflow
from mandor.specify.cli import demo
from mandor.specify.runtime import SpecifyWorkflows

FIXTURE = Path(__file__).parent / "fixtures" / "specify" / "workflow.yml"
P = "project-a"
RUN = "run-a"


@pytest.fixture
def ctx(tmp_path):
    access = ProjectAccessController()
    path = tmp_path / "registry.sqlite"
    store = tmp_path / "preview.sqlite"
    for p in (P, "project-b"):
        access.register_project(p)
    admin = PluginPrincipal(P, "admin", Role.PROJECT_ADMIN)
    op = PluginPrincipal(P, "operator", Role.OPERATOR)
    rev = PluginPrincipal(P, "reviewer", Role.REVIEWER)
    with PluginRegistry(path, access=access) as reg:
        for project in (P, "project-b"):
            principal = PluginPrincipal(project, "local-admin", Role.PROJECT_ADMIN)
            reg.install(principal, project, catalog_manifest("specify"), {}, expected_revision=0)
            reg.change(principal, project, "specify", "enable", expected_revision=1)
        yield SimpleNamespace(access=access, reg=reg, registry_path=path, store=store,
                              admin=admin, op=op, rev=rev)


def open_store(c, **kwargs):
    return SpecifyWorkflows(c.store, registry=c.reg, access=c.access, **kwargs)


def start(engine, c, read=FIXTURE.read_bytes, **kw):
    return engine.start(c.op, P, RUN, config_revision_id=kw.get("config", "config-a"), read=read)


def decision(report, key="decision-one", verdict="approve"):
    return {"gate_id": report["current_step"], "expected_revision": report["revision"],
            "fingerprint": report["fingerprint"], "verdict": verdict, "request_key": key}


def test_start_pause_restart_stale_gates_replay_and_terminal(ctx) -> None:
    with open_store(ctx) as engine:
        first = start(engine, ctx)
        assert first["current_step"] == "review-spec" and first["state"] == "PAUSED"
        assert [s["state"] for s in first["steps"]] == ["SIMULATED", "PAUSED"] + ["PENDING"] * 4
        assert start(engine, ctx) == first
    with open_store(ctx) as engine:
        # A first read on a newly opened mutable handle must not poison its subsequent write.
        assert engine.status(ctx.op, P, RUN) == first
        with pytest.raises(SpecifyError, match="stale_gate"):
            engine.review(ctx.rev, P, RUN, **{**decision(first), "gate_id": "review-plan"})
        with pytest.raises(SpecifyError, match="stale_gate"):
            engine.review(ctx.rev, P, RUN, **{**decision(first), "fingerprint": "0" * 64})
        second = engine.review(ctx.rev, P, RUN, **decision(first))
        assert second["current_step"] == "review-plan" and second["revision"] == 2
        with pytest.raises(SpecifyError, match="idempotency_conflict"):
            engine.review(ctx.rev, P, RUN, **decision(first, verdict="reject"))
        with pytest.raises(SpecifyError, match="stale_gate"):
            engine.review(ctx.rev, P, RUN, **decision(first, key="different"))
        final = engine.review(ctx.rev, P, RUN, **decision(second, "decision-two"))
        assert final["state"] == "COMPLETED" and final["revision"] == 3
        assert final["release_decision"] == "HOLD" and final["publish_authorized"] is False
        assert engine.review(ctx.rev, P, RUN, **decision(first)) == second
        assert start(engine, ctx) == final
    with open_store(ctx, read_only=True) as engine:
        assert engine.status(ctx.rev, P, RUN) == final
        with pytest.raises(SpecifyError, match="read_only"):
            engine.review(ctx.rev, P, RUN, **decision(first))


def test_immutable_snapshot_and_binding(ctx) -> None:
    data = json.loads(import_workflow(FIXTURE.read_bytes()).export_json())
    with open_store(ctx) as engine:
        before = start(engine, ctx)
        data["workflow"]["name"] = "Different authoring data"
        with pytest.raises(SpecifyError, match="version_conflict"):
            start(engine, ctx, read=lambda: json.dumps(data))
        with pytest.raises(SpecifyError, match="run_conflict"):
            start(engine, ctx, config="config-b")
        data["workflow"]["version"] = "2.0.0"
        newer = engine.start(ctx.op, P, "run-new", config_revision_id="config-b",
                             read=lambda: json.dumps(data))
        assert newer["fingerprint"] != before["fingerprint"]
        assert engine.status(ctx.op, P, RUN) == before
        ctx.reg.change(ctx.admin, P, "specify", "disable", expected_revision=2)
        with pytest.raises(PluginError, match="not_enabled"):
            engine.status(ctx.op, P, RUN)
        ctx.reg.change(ctx.admin, P, "specify", "enable", expected_revision=3)
        with pytest.raises(SpecifyError, match="binding_changed"):
            engine.review(ctx.rev, P, RUN, **decision(before))


def test_scope_no_read_elevation_implicit_review_or_evidence_leak(ctx) -> None:
    other = PluginPrincipal("project-b", "operator-b", Role.OPERATOR)
    own_reviewer = PluginPrincipal(P, ctx.op.actor_id, Role.REVIEWER)
    with open_store(ctx) as engine:
        with pytest.raises(PluginError, match="access_denied"):
            engine.inspect(other, P, lambda: pytest.fail("source loaded before scope check"))
        with pytest.raises(SpecifyError, match="access_denied"):
            engine.start(ctx.rev, P, RUN, config_revision_id="cfg",
                         read=lambda: pytest.fail("source loaded before permission check"))
        assert not ctx.store.exists()
        run = start(engine, ctx)
        for who, code in ((ctx.op, "access_denied"), (own_reviewer, "independent_reviewer_required")):
            with pytest.raises(SpecifyError, match=code):
                engine.review(who, P, RUN, **decision(run))
        with pytest.raises(PluginError, match="access_denied"):
            engine.status(ctx.op, "project-b", RUN)
        with pytest.raises(SpecifyError, match="unknown_run"):
            engine.status(other, "project-b", RUN)
        assert engine.status(ctx.op, P, RUN) == run
        assert not any(text in json.dumps(run) for text in ("{{", "Describe what", "claude"))
    assert b"Describe what you want" not in ctx.store.read_bytes()


def test_concurrent_verdict_exactly_once_across_connections(ctx) -> None:
    with open_store(ctx) as engine:
        first = start(engine, ctx)

    def approve(_):
        with (
            PluginRegistry(ctx.registry_path, access=ctx.access, read_only=True) as reg,
            SpecifyWorkflows(ctx.store, registry=reg, access=ctx.access) as engine,
        ):
            return engine.review(ctx.rev, P, RUN, **decision(first))
    with ThreadPoolExecutor(max_workers=2) as exe:
        a, b = exe.map(approve, range(2))
    assert a == b and a["revision"] == 2
    with sqlite3.connect(ctx.store) as db:
        assert db.execute("SELECT count(*) FROM verdicts").fetchone() == (1,)


def test_deny_fail_and_slot_are_deterministic_no_side_effects(monkeypatch) -> None:
    def forbid(*args, **kwargs):
        pytest.fail("Invoked network or external process from a manifest")

    monkeypatch.setattr(socket, "create_connection", forbid)
    monkeypatch.setattr(subprocess, "Popen", forbid)
    rejected = demo(FIXTURE.read_bytes, "reject")
    assert rejected["reviewed_gates"] == ["review-spec"] and rejected["state"] == "REJECTED"
    assert [s["state"] for s in rejected["steps"]] == ["SIMULATED", "REJECTED"] + ["NOT_RUN"] * 4
    data = {"schema_version": "1.0", "workflow": {"id": "fixture", "name": "Local", "version": "1.0.0"},
            "steps": [{"type": "slot", "id": "empty", "name": "Unfilled"},
                      {"type": "mandor-check", "id": "upper", "check": "fixture-ok"},
                      {"type": "mandor-check", "id": "lower", "check": "fixture-denied",
                       "x_mandor_needs": ["empty", "upper"]},
                      {"id": "unused", "command": "speckit.implement"}]}
    result = demo(lambda: json.dumps(data), "approve")
    assert result["state"] == "FAILED" and result["current_step"] is None
    assert [s["state"] for s in result["steps"]] == ["SKIPPED", "PASSED", "FAILED", "NOT_RUN"]


def test_missing_malformed_store_and_source_leave_no_snapshot(ctx, tmp_path) -> None:
    with (
        open_store(ctx, read_only=True) as engine,
        pytest.raises(SpecifyError, match="store_unavailable"),
    ):
        engine.status(ctx.op, P, RUN)
    assert not ctx.store.exists()
    with open_store(ctx) as engine, pytest.raises(SpecifyError):
        start(engine, ctx, read=lambda: b"!!foo")
    assert not ctx.store.exists()
    with sqlite3.connect(ctx.store) as other:
        other.execute("CREATE TABLE not_mandor (x TEXT)")
    with open_store(ctx) as engine, pytest.raises(SpecifyError, match="wrong_store"):
        start(engine, ctx)
    with sqlite3.connect(ctx.store) as other:
        assert other.execute("SELECT name FROM sqlite_schema").fetchall() == [("not_mandor",)]
    link = tmp_path / "link.sqlite"
    link.symlink_to(ctx.store)
    with (
        SpecifyWorkflows(link, registry=ctx.reg, access=ctx.access) as engine,
        pytest.raises(SpecifyError, match="untrusted_store"),
    ):
        start(engine, ctx)


def test_revocation_during_import_and_read_only_handle_do_not_create_state(ctx) -> None:
    def revoke():
        ctx.reg.change(ctx.admin, P, "specify", "disable", expected_revision=2)
        ctx.reg.change(ctx.admin, P, "specify", "enable", expected_revision=3)
        return FIXTURE.read_bytes()

    with open_store(ctx, read_only=True) as engine, pytest.raises(SpecifyError, match="read_only"):
        start(engine, ctx, read=lambda: pytest.fail("read on a read-only start"))
    with open_store(ctx) as engine, pytest.raises(SpecifyError, match="binding_changed"):
        start(engine, ctx, read=revoke)
    assert not ctx.store.exists()


def test_failed_receipt_insert_rolls_back_gate_and_all_derived_steps(ctx) -> None:
    with open_store(ctx) as engine:
        paused = start(engine, ctx)
    # Fail inside the transaction, after updating the run but before persisting its replay receipt.
    with sqlite3.connect(ctx.store) as connection:
        connection.execute("""CREATE TRIGGER fixture_receipt_abort BEFORE INSERT ON verdicts
                          BEGIN SELECT RAISE(ABORT,'fixture failure'); END""")
    with open_store(ctx) as engine, pytest.raises(SpecifyError, match="store_unavailable"):
        engine.review(ctx.rev, P, RUN, **decision(paused))
    with open_store(ctx, read_only=True) as engine:
        assert engine.status(ctx.op, P, RUN) == paused
    with sqlite3.connect(ctx.store) as connection:
        assert connection.execute("SELECT count(*) FROM verdicts").fetchone() == (0,)
        connection.execute("DROP TRIGGER fixture_receipt_abort")
    with open_store(ctx) as engine:
        assert engine.review(ctx.rev, P, RUN, **decision(paused))["current_step"] == "review-plan"


def test_damaged_persisted_plan_is_not_reported_as_success(ctx) -> None:
    with open_store(ctx) as engine:
        start(engine, ctx)
    with sqlite3.connect(ctx.store) as connection:
        connection.execute("UPDATE definitions SET plan_digest=?", ("0" * 64,))
    with (
        open_store(ctx, read_only=True) as engine,
        pytest.raises(SpecifyError, match="damaged_snapshot"),
    ):
        engine.status(ctx.op, P, RUN)
