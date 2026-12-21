import json
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "ui/dashboard/reui-preview/src/audit-fixture.v1.json"


def test_preview_fixture_matches_canonical_project_audit_projection():
    process = subprocess.run(
        [sys.executable, str(ROOT / "tools/dashboard_audit_fixture.py")],
        check=True, capture_output=True, text=True, timeout=15,
    )
    data = json.loads(process.stdout)
    assert data == json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert [row["audit_id"] for row in data["items"]] == [
        "audit_001", "audit_002", "audit_003", "audit_004",
    ]
    assert all(set(row) == {"audit_id", "action", "occurred_at"} for row in data["items"])


def test_invalid_preview_scope_stops_before_transport():
    read = runpy.run_path(str(ROOT / "tools/dashboard_audit_fixture.py"))["read_preview_audit"]
    transport = Mock()
    for project in ("", " ", "preview-other"):
        with pytest.raises(ValueError, match="invalid fixture scope"):
            read(transport, project)
    transport.handle.assert_not_called()


def test_fixture_query_failure_or_mixed_scope_does_not_emit_partial_data():
    read = runpy.run_path(str(ROOT / "tools/dashboard_audit_fixture.py"))["read_preview_audit"]
    transport = Mock()
    transport.handle.return_value = {"ok": False, "error": {"code": "forbidden"}}
    with pytest.raises(RuntimeError, match="fixture audit query unavailable"):
        read(transport, "preview-local")
    transport.handle.return_value = {
        "ok": True,
        "data": {"items": [{"kind": "audit", "project_id": "preview-other", "values": {}}]},
    }
    with pytest.raises(ValueError, match="unexpected fixture audit row"):
        read(transport, "preview-local")
    transport.handle.assert_called_with({
        "kind": "query", "name": "audit", "payload": {"project_id": "preview-local", "limit": 10},
    })


def test_audit_pages_match_actual_read_boundary_and_bundled_browser_fixture():
    process = subprocess.run(
        [sys.executable, str(ROOT / "tools/dashboard_audit_fixture.py"), "--pages"],
        check=True, capture_output=True, text=True, timeout=15,
    )
    data = json.loads(process.stdout)
    assert data == json.loads((FIXTURE.parent / "audit-pages.v1.json").read_text(encoding="utf-8"))
    pages = {
        group["action"]: [[row["audit_id"] for row in page] for page in group["pages"]]
        for group in data["groups"]
    }
    assert pages == {
        "": [["audit_001", "audit_002"], ["audit_003", "audit_004"]],
        "review.requested": [["audit_002"]],
        "run.created": [["audit_001", "audit_003"], ["audit_004"]],
    }
    assert all(
        set(row) == {"audit_id", "action", "occurred_at"}
        for group in data["groups"] for page in group["pages"] for row in page
    )


def test_audit_page_rejects_invalid_scope_or_bounds_and_returns_empty_project():
    from mandor_lab.application import ApplicationBoundary
    from mandor_lab.storage.sqlite import SQLiteStore
    from mandor_lab.transport.local import LocalTransport

    with SQLiteStore.open(":memory:") as store:
        store.create_project("empty", "Empty fixture")
        with store.transaction() as connection:
            connection.execute("PRAGMA query_only = ON")
        transport = LocalTransport(ApplicationBoundary(store=store))
        for invalid in (
            {"project_id": " "}, {"size": 0}, {"size": 101}, {"size": True},
            {"page": False}, {"page": -1}, {"page": 1001}, {"action": []},
        ):
            result = transport.handle({
                "kind": "query", "name": "audit_page",
                "payload": {"project_id": "empty", **invalid},
            })
            assert not result["ok"]
        result = transport.handle({
            "kind": "query", "name": "audit_page",
            "payload": {"project_id": "empty", "action": "unmatched", "size": 1},
        })
        assert result["ok"]
        assert result["data"] == {"project_id": "empty", "items": [], "has_next": False}
