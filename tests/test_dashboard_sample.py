"""Integration and refusal cases for the explicit on-disk synthetic sample command."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest

from mandor.dashboard import sample
from mandor.dashboard._sample_data import PROJECT, RESTRICTED_MARKER
from mandor.dashboard.model import Dashboard, Denied
from mandor.dashboard.snapshot import SealedSnapshot
from mandor.project_access import Role


def invoke(*args):
    return subprocess.run(
        [sys.executable, "-m", "mandor.dashboard.sample", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def test_cli_creates_readable_scoped_sealed_sample(tmp_path):
    destination = tmp_path / "private-test-path"
    receipt = invoke("--output-dir", destination)
    assert receipt.returncode == 0 and not receipt.stderr
    assert str(destination) not in receipt.stdout
    assert "synthetic, sealed, local only" in receipt.stdout
    assert PROJECT in receipt.stdout
    database = destination / sample.SAMPLE_FILENAME
    assert [entry.name for entry in destination.iterdir()] == [sample.SAMPLE_FILENAME]
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    assert stat.S_IMODE(database.stat().st_mode) == 0o400
    assert database.stat().st_nlink == 1
    original = database.read_bytes()
    assert original[18:20] == b"\x01\x01"
    SealedSnapshot(database).check()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchone() is None
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE project_id = ?", ("preview-other",)
        ).fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM projects")
    desk = Dashboard(database, PROJECT, Role.AUDITOR, b"a" * 32)
    overview = desk.overview()
    assert overview["mode"] == "local_read_only"
    views = {item["id"]: item["count"] for item in overview["views"]}
    assert len(views) == 13 and all(count > 0 for count in views.values())
    assert views["tasks"] == 18 and views["config"] == 2
    assert desk.records("tasks")["has_next"]
    assert desk.records("config", status="active")["items"]
    assert RESTRICTED_MARKER not in json.dumps(desk.records("audit"))
    with pytest.raises(Denied):
        replace(desk, project="project-not-in-the-database").overview()
    assert [entry.name for entry in destination.iterdir()] == [sample.SAMPLE_FILENAME]
    assert database.read_bytes() == original
    assert stat.S_IMODE(database.stat().st_mode) == 0o400


@pytest.mark.parametrize("case", ["file", "directory", "empty_directory", "link", "dangling_link"])
def test_cli_never_overwrites_any_existing_output(tmp_path, case):
    target = tmp_path / "destination-must-not-appear-in-logs"
    anchor = tmp_path / "operator-owned.sqlite"
    anchor.write_bytes(b"operator data stays")
    if case == "file":
        target.write_bytes(anchor.read_bytes())
    elif case == "directory":
        target.mkdir()
        (target / sample.SAMPLE_FILENAME).write_bytes(anchor.read_bytes())
    elif case == "empty_directory":
        target.mkdir()
    else:
        target.symlink_to(anchor if case == "link" else tmp_path / "absent")
    names = set(tmp_path.iterdir())
    identity = target.lstat()
    result = invoke("--output-dir", target)
    assert result.returncode == 2 and not result.stdout
    assert target.name not in result.stderr
    assert set(tmp_path.iterdir()) == names and target.lstat() == identity
    assert anchor.read_bytes() == b"operator data stays"
    if case == "directory":
        assert (target / sample.SAMPLE_FILENAME).read_bytes() == anchor.read_bytes()


@pytest.mark.parametrize("arg", ["--database", "--credentials", "--output", "--project"])
def test_cli_refuses_other_inputs_without_echoing_them(tmp_path, arg):
    destination = tmp_path / "uncreated"
    credential_like = "caller-value-must-not-appear"
    receipt = invoke("--output-dir", destination, arg, credential_like)
    assert receipt.returncode == 2 and not receipt.stdout
    assert credential_like not in receipt.stderr
    assert not destination.exists()


def test_refuses_unsafe_parent_without_creating_a_directory(tmp_path):
    parent = tmp_path / "shared"
    parent.mkdir()
    parent.chmod(0o777)
    result = invoke("--output-dir", parent / "candidate")
    assert result.returncode == 2 and not result.stdout
    assert not list(parent.iterdir())


def test_failed_seal_never_publishes_a_database(tmp_path, monkeypatch, capsys):
    def abandoned(database):
        database.write_bytes(b"not a database")
        database.with_name(database.name + "-wal").touch()
        raise sample.Unavailable

    monkeypatch.setattr(sample, "_build", abandoned)
    target = tmp_path / "failed"
    assert sample.main(["--output-dir", str(target)]) == 2
    result = capsys.readouterr()
    assert not result.out and str(target) not in result.err
    assert not target.exists()


def test_no_replace_even_if_final_path_is_claimed_during_publication(tmp_path, monkeypatch):
    link = os.link

    def claimed(source, destination, **kwargs):
        destination.write_bytes(b"another local file")
        return link(source, destination, **kwargs)

    monkeypatch.setattr(sample.os, "link", claimed)
    destination = tmp_path / "candidate"
    with pytest.raises(FileExistsError):
        sample.create_sample(destination)
    assert [entry.name for entry in destination.iterdir()] == [sample.SAMPLE_FILENAME]
    assert (destination / sample.SAMPLE_FILENAME).read_bytes() == b"another local file"
