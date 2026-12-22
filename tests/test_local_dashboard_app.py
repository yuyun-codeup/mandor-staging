"""Exercise the same SQLite reader and literal-loopback HTTP boundary as the operator."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from dataclasses import replace
from http.client import HTTPConnection

import pytest

from mandor.dashboard.attachments import Attachments
from mandor.dashboard.model import Dashboard, Denied, InvalidQuery, Missing, Unavailable
from mandor.dashboard.server import DashboardServer, main
from mandor.plugins import PluginPrincipal, PluginRegistry, catalog_manifest
from mandor.project_access import ProjectAccessController, Role
from mandor.storage.sqlite import SQLiteStore


def seal(database):
    # Only a disposable backup owned by this test is converted, never a live source.
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    database.chmod(0o400)


def directory_bytes(directory):
    return {entry.name: entry.read_bytes() for entry in directory.iterdir() if entry.is_file()}


@pytest.fixture
def local(tmp_path):
    db = tmp_path / "source.db"
    with SQLiteStore.open(db) as store:
        store.create_project("one", "Private project label")
        store.create_project("two", "Private neighbor label")
        for n in range(70):
            store.create_task(
                f"private_{n:04}", "one", "sensitive title", state="ready" if n % 2 else "review"
            )
        store.create_task("foreign_internal", "two", "neighbor", state="failed")
        store.create_run(
            "hidden_run", "one", "private_0000", workflow_id="release", state="succeeded"
        )
        store.create_step(
            "hidden_step", "one", "hidden_run", kind="execute", role="worker", state="ready"
        )
        store.create_attempt("hidden_attempt", "one", "hidden_run", "hidden_step", state="unknown")
        with store.transaction() as c:
            c.execute(
                "INSERT INTO audit_records VALUES(?,?,?,?,?,?)",
                (
                    "secret_audit",
                    "one",
                    "operator.health.observed",
                    "private_actor",
                    "2026-01-14T12:30:00Z",
                    '{"status":"degraded","secret":"raw-secret"}',
                ),
            )
        # A closed DB is observed. No test invokes migrations through the dashboard.
    seal(db)
    return Dashboard(db, "one", Role.OPERATOR, bytes(range(32)))


def test_projection_and_pagination(local):
    before = directory_bytes(local.database.parent)
    overview = local.overview()
    assert overview["mode"] == "local_read_only"
    assert overview["health_observation"] == {
        "state": "degraded",
        "observed_at": "2026-01-14T12:30:00Z",
    }
    assert overview["plugins"] == {"state": "not_attached", "items": []}
    cards = {v["id"]: v for v in overview["views"]}
    assert cards["tasks"]["count"] == 70
    assert cards["audit"] == {
        "id": "audit",
        "label": "Audit trail",
        "allowed": False,
        "count": None,
    }
    seen = set()
    for page in range(6):
        rows = local.records("tasks", page=page)
        assert rows["has_next"] is (page < 5)
        for item in rows["items"]:
            assert item["ref"] not in seen
            seen.add(item["ref"])
    assert len(seen) == 70
    first = local.records("tasks", status="review")["items"][0]
    details = local.records("tasks", ref=first["ref"])["items"][0]
    assert all(f["label"] != "Title" for f in details["fields"])
    runs = local.records("runs", parent="tasks:" + first["ref"])["items"]
    run = local.records("runs", ref=runs[0]["ref"])["items"][0]
    assert run["specify"] == {"state": "not_attached"}
    assert run["fields"][0]["value"] == first["ref"]
    pin = next(f for f in run["fields"] if f.get("view") == "workflows")
    observation = local.records("workflows", ref=pin["value"])["items"][0]["fields"]
    assert {"label": "Catalog workflow", "value": "release"} in observation
    assert {"label": "Runs using this pin", "value": 1} in observation
    assert len(local.records("attempts", parent="runs:" + run["ref"])["items"]) == 1
    for name in cards:
        if name != "audit":
            assert local.records(name)["view"] == name
    assert "hidden_" not in json.dumps(run) and "private_" not in json.dumps(details)
    assert directory_bytes(local.database.parent) == before


def test_scope_roles_missing_and_private_handles(local):
    with pytest.raises(Denied):
        local.records("audit")
    with pytest.raises(Denied):
        replace(local, project="not present").overview()
    auditor = replace(local, role=Role.AUDITOR)
    audit = auditor.records("audit")["items"][0]
    safe = json.dumps(auditor.records("audit", ref=audit["ref"]))
    for raw in ("secret_audit", "private_actor", "raw-secret", "payload", "foreign_internal"):
        assert raw not in safe
    foreign = replace(local, project="two").records("tasks")["items"][0]["ref"]
    with pytest.raises(Missing):
        local.records("tasks", ref=foreign)
    with pytest.raises(Missing):
        replace(local, key=b"x" * 32).records(
            "tasks", ref=local.records("tasks")["items"][0]["ref"]
        )
    for options in (
        {"ref": "private_0001"},
        {"page": True},
        {"status": "secret"},
        {"parent": "audit:" + foreign},
        {"ref": foreign, "status": "ready"},
    ):
        with pytest.raises(InvalidQuery):
            local.records("tasks", **options)


def test_frozen_source_is_fenced_and_not_seeded(local, tmp_path):
    missing = tmp_path / "missing"
    with pytest.raises(Unavailable):
        replace(local, database=missing).overview()
    assert not missing.exists()
    invalid = tmp_path / "broken.db"
    invalid.write_bytes(b"not a database")
    invalid.chmod(0o400)
    with pytest.raises(Unavailable):
        replace(local, database=invalid).overview()
    assert invalid.read_bytes() == b"not a database"
    # Even a byte-identical replacement is a different inode/generation.
    replacement = tmp_path / "replacement.db"
    replacement.write_bytes(local.database.read_bytes())
    replacement.chmod(0o400)
    replacement.replace(local.database)
    with pytest.raises(Unavailable):
        local.overview()
    assert replace(local).overview()["storage"] == "readable"


def test_reject_writable_or_wal_sources_without_creating_sidecars(local, tmp_path):
    unsafedb = tmp_path / "writer.db"
    with SQLiteStore.open(unsafedb) as writer:
        writer.create_project("live", "test source")
        before = directory_bytes(tmp_path)
        with pytest.raises(Unavailable):
            replace(local, database=unsafedb)
        assert directory_bytes(tmp_path) == before
    # Do not mistake a WAL header with absent sidecars for a complete rollback backup.
    unsafedb.chmod(0o400)
    assert unsafedb.read_bytes()[18:20] == bytes((2, 2))
    before = directory_bytes(tmp_path)
    with pytest.raises(Unavailable):
        replace(local, database=unsafedb)
    assert directory_bytes(tmp_path) == before
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = local.database.parent / (local.database.name + suffix)
        sidecar.write_bytes(b"not authoritative")
        before = directory_bytes(tmp_path)
        with pytest.raises(Unavailable):
            local.overview()
        assert directory_bytes(tmp_path) == before
        sidecar.unlink()
    assert local.overview()["storage"] == "readable"
    local.database.chmod(0o600)
    with pytest.raises(Unavailable):
        local.overview()
    seal(local.database)
    with pytest.raises(Unavailable):
        local.overview()  # old generation cannot silently rebind


def test_snapshot_schema_mismatch(local, tmp_path):
    other = tmp_path / "other.db"
    other.write_bytes(local.database.read_bytes())
    with closing(sqlite3.connect(other)) as conn, conn:
        conn.execute("DELETE FROM schema_migrations WHERE version=4")
    seal(other)
    with pytest.raises(Unavailable):
        replace(local, database=other).overview()


def test_registry_attachment_uses_real_scoped_read_api(local, tmp_path):
    plugin = tmp_path / "registry.db"
    access = ProjectAccessController()
    access.register_project("one")
    admin = PluginPrincipal("one", "test-admin", Role.PROJECT_ADMIN)
    with PluginRegistry(plugin, access=access) as reg:
        reg.install(
            admin,
            "one",
            catalog_manifest("fake-tracker"),
            {"fixture_ref": "fixture://tracker/ready"},
        )
        reg.change(admin, "one", "fake-tracker", "enable", expected_revision=1)
    seal(plugin)
    before = directory_bytes(tmp_path)
    attached = replace(local, attachments=Attachments(plugin))
    assert attached.overview()["plugins"] == {
        "state": "connected",
        "items": [{"name": "fake-tracker", "enabled": True, "revision": 2}],
    }
    assert replace(attached, project="two").overview()["plugins"] == {
        "state": "connected",
        "items": [],
    }
    assert directory_bytes(tmp_path) == before
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar = tmp_path / (plugin.name + suffix)
        sidecar.touch()
        assert attached.overview()["plugins"] == {"state": "unavailable", "items": []}
        sidecar.unlink()
    assert directory_bytes(tmp_path) == before


def test_no_silent_optional_empty(local, tmp_path):
    # Explicit but missing optional source does not silently create a registry or report an empty list.
    alt = replace(
        local, attachments=Attachments(tmp_path / "missing-plugins.db", tmp_path / "no-specify.db")
    )
    assert alt.overview()["plugins"] == {"state": "unavailable", "items": []}
    ref = alt.records("runs")["items"][0]["ref"]
    assert alt.records("runs", ref=ref)["items"][0]["specify"] == {"state": "unavailable"}
    assert not (tmp_path / "missing-plugins.db").exists()


@contextmanager
def served(model, tmp_path):
    (tmp_path / "local.html").write_text("<title>Operator desk</title>")
    with DashboardServer(model, tmp_path) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(3)


def request(server, path, *, method="GET", token=True, **headers):
    if token:
        headers.setdefault("X-Mandor-Session", server.session)
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
    try:
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def test_literal_loopback_source_is_read_only(local, tmp_path):
    before = local.database.read_bytes()
    with served(local, tmp_path) as server:
        assert server.server_address[0] == "127.0.0.1"
        assert "#session=" in server.launch_url
        status, headers, body = request(server, "/")
        assert status == 200 and server.session.encode() not in body
        assert (
            headers["Cache-Control"] == "no-store" and "Access-Control-Allow-Origin" not in headers
        )
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
        assert request(server, "/api/v1/overview", token=False)[0] == 403
        for header in (
            {"Host": "localhost"},
            {"Origin": "https://different.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
            {"X-Mandor-Session": "unrelated"},
        ):
            assert request(server, "/api/v1/overview", **header)[0] == 403
        assert request(server, "/api/v1/overview", Origin=server.origin)[0] == 200
        assert request(server, "/api/v1/views/audit")[0] == 403
        assert request(server, "/api/v1/views/tasks?role=project_admin")[0] == 400
        assert request(server, "/api/v1/views/tasks?project=two")[0] == 400
        assert request(server, "/api/v1/views/tasks?page=1&page=2")[0] == 400
        assert request(server, "/api/v1/views/tasks?status=failed")[0] == 200
        for url in (
            "/api/v1/command",
            "/../../outside",
            "/fixtures.json",
            "/local.html",
            "/package.json",
        ):
            assert request(server, url)[0] == 404
        assert request(server, "/api/v1/views/tasks", method="POST")[0] >= 400
        assert request(server, "/api/v1/views/tasks", method="OPTIONS")[0] >= 400
    assert before == local.database.read_bytes()


def test_cli_does_not_initialize_a_database(tmp_path, capsys):
    assert main(["--database", str(tmp_path / "absent.db"), "--project", "one"]) == 2
    assert not (tmp_path / "absent.db").exists()
    assert str(tmp_path) not in capsys.readouterr().err
