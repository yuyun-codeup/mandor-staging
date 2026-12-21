import json
import runpy
from pathlib import Path

from mandor_lab.application import ApplicationBoundary
from mandor_lab.observability.dashboard import _lease_status
from mandor_lab.project_access import Role
from mandor_lab.storage.sqlite import SQLiteStore
from mandor_lab.transport.local import LocalTransport

FIXTURE = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/dashboard_operator_fixture.py"))


def test_rebuilt_fixture_has_canonical_signals_and_never_exports_private_data():
    fixture = FIXTURE["build_fixture"]()
    assert fixture == FIXTURE["build_fixture"]()
    encoded = json.dumps(fixture)
    for private in (
        FIXTURE["RESTRICTED_MARKER"], "artifact_restricted", "task_outside", "audit_other",
        "payload_json", "external_handle", "runner_id", "owner_id", "actor_id",
        "target_ref", "secret", "idempotency", "file://",
    ):
        assert private not in encoded
    ready = fixture["views"]["ready:project_admin"]
    assert ready["overview"]["health"] == "ok"
    assert ready["overview"]["slo"]["p95_ms"] == 84
    assert ready["overview"]["unknown"] == ready["overview"]["dead_letters"] == 0
    assert ready["emergency_brake"] == "disengaged"
    incident = fixture["views"]["incident:project_admin"]
    assert incident["overview"]["health"] == "degraded"
    assert incident["overview"]["unknown"] == incident["overview"]["dead_letters"] == 1
    assert incident["emergency_brake"] == "engaged"
    attempt = next(a for a in incident["attempts"] if a["attempt_id"] == "att_runner")
    assert (attempt["state"], attempt["lease_status"], attempt["fence_generation"]) == (
        "unknown", "stale", 7,
    )
    assert incident["publishes"][0]["target_drift"]
    assert incident["publishes"][0]["reviewed_head"] == "a" * 40
    assert incident["gates"][0]["evidence_visibility"] == "withheld"
    assert incident["outbox"][1]["attempts"] == 3
    assert any(event["correlation_id"] == "corr_recovery" for event in incident["log"])
    empty = fixture["views"]["empty:project_admin"]
    assert empty["overview"]["health"] == empty["emergency_brake"] == "unavailable"
    assert empty["overview"]["slo"] is None
    for records in ("runs", "attempts", "log", "gates", "publishes", "outbox", "dead_letters"):
        assert empty[records] == []


def test_policy_scope_and_role_cannot_be_widened_by_query_payload():
    with SQLiteStore.open(":memory:") as store:
        read, seed, transport = (FIXTURE[item] for item in ("read", "seed", "transport"))
        seed(store, incident=True)
        with store.transaction() as connection:
            connection.execute("PRAGMA query_only = ON")
        local = transport(store, Role.WORKER)
        denied = read(local, project_id="preview-other", role="project_admin")
        assert not denied["ok"] and denied["error"]["code"] == "forbidden"
        unavailable = read(LocalTransport(ApplicationBoundary(store=store)), project_id="preview-local")
        assert not unavailable["ok"] and unavailable["error"]["code"] == "forbidden"
        role_test = read(local, project_id="preview-local", role="project_admin")
        assert role_test["ok"] and not role_test["data"]["audit_allowed"]
        assert role_test["data"]["role"] == "worker"
        assert all(row["timeline"] for row in role_test["data"]["log"])
        assert all(row["action"] != "operator.slo.observed" for row in role_test["data"]["log"])
        assert role_test["data"]["outbox"]
        for command in ("operator_dashboard", "publish", "retry", "replay", "approve"):
            result = local.handle({
                "kind": "command", "name": command, "payload": {"project_id": "preview-local"},
            })
            assert not result["ok"]
        with store.transaction() as connection:
            assert connection.execute("PRAGMA query_only").fetchone()[0] == 1


def test_lease_runtime_comparison_handles_fraction_and_offset_without_false_green():
    now = "2026-01-15T10:10:00Z"
    assert _lease_status("2026-01-15T10:10:00.001Z", now) == "active"
    assert _lease_status("2026-01-15T11:10:00+01:00", now) == "stale"
    assert _lease_status("not a timestamp", now) == "unavailable"
    assert _lease_status("2026-01-15T10:20:00", now) == "unavailable"
