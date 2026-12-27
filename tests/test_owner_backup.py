"""User commands on one canonical operation. Only the billable transport is controlled."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys

import pytest
from test_owner_task_cli import workflow  # noqa: F401 - reuse one upstream controlled provider setup.

from mandor import cli, owner_task


@pytest.fixture
def finished(workflow, tmp_path, capsys, monkeypatch):  # noqa: F811
    root, project, run, args, flags, _, calls = workflow
    assert cli.main(["owner-task", "execute", *args, *flags]) == 0, capsys.readouterr().err
    status = json.loads(capsys.readouterr().out)
    monkeypatch.delenv("MANDOR_CODEX_API_KEY")
    common = ["--project", project, "--run", run, "--commit", status["commit_sha"],
              "--artifact-sha256", status["artifact_sha256"]]
    private = tmp_path / "results"
    private.mkdir(mode=0o700)
    return root, private, common, status, calls


def call(op, common, src, target, extra=()):
    flag = "--state-dir" if op == "snapshot" else "--archive"
    return cli.main(["owner-backup", op, *common, flag, str(src), "--output", str(target), *extra])


def contents(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


def test_real_snapshot_restore_and_readonly_cli_fresh_process(finished, capsys):
    root, base, common, state, calls = finished
    archive, restored = base / "archive", base / "restored"
    before = contents(root)
    assert call("snapshot", common, root, archive) == 0, capsys.readouterr().err
    first = json.loads(capsys.readouterr().out)
    digest = first["manifest_sha256"]
    assert hashlib.sha256((archive / "manifest.json").read_bytes()).hexdigest() == digest
    assert call("restore", common, archive, restored, ["--manifest-sha256", digest]) == 0
    second = json.loads(capsys.readouterr().out)
    base_verify = ["owner-backup", "verify", *common, "--archive", str(archive), "--manifest-sha256", digest]
    assert cli.main([*base_verify, "--restored", str(restored)]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified == {**second, "operation": "verify"}
    assert cli.main([*base_verify, "--restored", str(root)]) == 1
    moved = base / "copied"
    shutil.copytree(restored, moved)
    assert cli.main([*base_verify, "--restored", str(moved)]) == 1
    assert first["graph_sha256"] == second["graph_sha256"]
    assert (second["audit_count"], second["outbox_count"]) == (3, 3)
    assert second["fresh_reopen_verified"] and not second["provider_used"]
    assert second["decision"] == "HOLD" and not second["release_authorized"]
    cmd = [sys.executable, "-m", "mandor", "owner-task", "status", "--state-dir", str(restored),
           "--project", state["project_id"], "--run", state["run_id"]]
    observed = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=10)
    assert json.loads(observed.stdout) == state
    assert owner_task.export_review(restored, state["project_id"], state["run_id"])[1] == b"Add a zero-input test."
    assert before == contents(root) and len(calls) == 1
    for new in (archive, restored):
        assert not any(p.name.startswith("provider-") or p.name in {"account.json", "plugins.sqlite"}
                       for p in new.rglob("*"))
    assert "Add a zero-input test." not in (json.dumps(first) + json.dumps(second) + observed.stdout)


@pytest.mark.parametrize("damage", ["project", "run", "commit", "artifact", "missing-cas", "wrong-cas",
                                     "neighbor", "extra-table", "extra-config", "broken-audit", "version-text",
                                     "overlap", "existing", "symlink", "wrong-db", "wal-header"])
def test_invalid_source_or_target_does_not_publish(finished, damage, capsys):
    root, base, common, state, calls = finished
    target = base / "bad"
    db = root / "owner.sqlite"
    if damage in ("project", "run", "commit", "artifact"):
        flag = {"project": "--project", "run": "--run", "commit": "--commit",
                "artifact": "--artifact-sha256"}[damage]
        common[common.index(flag) + 1] = {"project": "neighbor", "run": "other",
                                         "commit": "e"*40, "artifact": "b"*64}[damage]
    if damage in ("missing-cas", "wrong-cas"):
        path = next(root.glob("cas-*/*/" + state["artifact_sha256"]))
        if damage == "wrong-cas":
            path.write_bytes(b"wrong")
        else:
            path.unlink()
    if damage in ("neighbor", "extra-table", "extra-config", "broken-audit", "version-text"):
        with sqlite3.connect(db) as con:
            if damage == "neighbor":
                con.execute("INSERT INTO projects (project_id,name,created_at) VALUES('foreign','secret','now')")
            if damage == "extra-table":
                con.execute("CREATE TABLE foreign_private(value TEXT)")
            if damage == "extra-config":
                con.execute("""INSERT INTO project_config_revisions(project_id,revision_id,version,
                                payload_json,created_at) VALUES(?, 'test', 1, '{}', 'now')""",
                            (state["project_id"],))
            if damage == "version-text":
                con.execute("UPDATE tasks SET version='unrelated private note'")
            if damage == "broken-audit":
                con.execute("DELETE FROM audit_records WHERE action='owner.dispatch.reserved'")
    if damage == "overlap":
        target = root / "archive"
    if damage == "existing":
        target.mkdir()
        (target / "untouched").write_text("sentinel")
    if damage == "symlink":
        link = base / "link"
        link.symlink_to(root, target_is_directory=True)
        root = link
    if damage == "wal-header":
        with sqlite3.connect(db) as item:
            assert item.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        item.close()
        assert not db.with_name("owner.sqlite-shm").exists()
    if damage == "wrong-db":
        unregistered = base / "foreign"
        unregistered.mkdir(mode=0o700)
        (unregistered / "owner.sqlite").write_bytes(b"not an enrolled database")
        (unregistered / "owner.sqlite").chmod(0o600)
        root = unregistered
    before = contents(root)
    assert call("snapshot", common, root, target) == 1
    assert "Add a zero-input test." not in capsys.readouterr().err
    assert contents(root) == before and len(calls) == 1
    if damage == "existing":
        assert (target / "untouched").read_text() == "sentinel"
    else:
        assert not target.exists()


@pytest.mark.parametrize("damage", ["pin", "sqlite", "missing", "manifest", "foreign", "source-link"])
def test_restore_rejects_corrupt_copy_or_partial_bundle(finished, damage, capsys):
    root, base, common, state, calls = finished
    arc = base / "arc"
    assert call("snapshot", common, root, arc) == 0, capsys.readouterr().err
    pin = json.loads(capsys.readouterr().out)["manifest_sha256"]
    if damage == "pin":
        pin = "f" * 64
    if damage == "sqlite":
        path = arc / "owner.sqlite"
        path.chmod(0o600)
        path.write_bytes(path.read_bytes() + b"tampered")
    if damage == "missing":
        next(arc.glob("cas-*/*/" + state["artifact_sha256"])).unlink()
    if damage == "manifest":
        path = arc / "manifest.json"
        path.chmod(0o600)
        d = json.loads(path.read_text())
        d["audit_count"] += 1
        path.write_bytes(owner_task.encode(d) + b"\n")
        pin = hashlib.sha256(path.read_bytes()).hexdigest()
    if damage == "foreign":
        (arc / "account.json").write_text("do not copy")
    if damage == "source-link":
        meta = next(arc.glob("cas-*/*/" + state["artifact_sha256"] + ".json"))
        meta.unlink()
        meta.symlink_to(root / "owner.sqlite")
    out = base / "nope"
    assert call("restore", common, arc, out, ["--manifest-sha256", pin]) == 1
    assert not out.exists() and len(calls) == 1


def test_deleted_pages_and_unrelated_private_files_not_exported(finished, capsys):
    root, base, common, _, calls = finished
    sentinel = "non-exported-deleted-customer-record-" * 100
    with sqlite3.connect(root / "owner.sqlite") as con:
        con.execute("PRAGMA secure_delete=OFF")
        con.execute("CREATE TABLE previous_private(value TEXT)")
        con.execute("INSERT INTO previous_private VALUES(?)", (sentinel,))
        con.commit()
        con.execute("DROP TABLE previous_private")
    (root / "do-not-copy-account.json").write_text(sentinel)
    arc = base / "arc"
    assert call("snapshot", common, root, arc) == 0, capsys.readouterr().err
    assert all(sentinel.encode() not in p.read_bytes() for p in arc.rglob("*") if p.is_file())
    assert not (arc / "do-not-copy-account.json").exists() and len(calls) == 1
