"""Test the explicit owner-facing ReUI + Specify fixture command."""

from __future__ import annotations

import json
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing

import pytest

from mandor.dashboard.joined_sample import STORE_NAMES, create_joined_sample
from mandor.dashboard.snapshot import SealedSnapshot, Unavailable


def _read_only(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def test_joined_sample_has_three_sealed_same_scope_stores(tmp_path):
    destination = create_joined_sample(tmp_path / "joined")
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    assert sorted(path.name for path in destination.iterdir()) == sorted(STORE_NAMES)

    for name in STORE_NAMES:
        path = destination / name
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
        assert path.stat().st_nlink == 1
        SealedSnapshot(path).check()
        assert not any(
            (destination / f"{name}{suffix}").exists()
            for suffix in ("-wal", "-shm", "-journal")
        )

    with _read_only(destination / "core.sqlite") as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM projects WHERE project_id=?", ("private-owner-scope",)
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT project_id, run_id FROM runs WHERE run_id=?",
            ("private-paused-run",),
        ).fetchone() == ("private-owner-scope", "private-paused-run")

    with _read_only(destination / "plugins.sqlite") as connection:
        assert connection.execute(
            "SELECT project_id, plugin_id, state FROM plugin_revisions "
            "WHERE project_id=? ORDER BY revision DESC LIMIT 1",
            ("private-owner-scope",),
        ).fetchone() == ("private-owner-scope", "specify", "enabled")

    with _read_only(destination / "specify.sqlite") as connection:
        row = connection.execute(
            "SELECT project, run, states FROM runs WHERE project=? AND run=?",
            ("private-owner-scope", "private-paused-run"),
        ).fetchone()
        assert row is not None
        assert json.loads(row[2]) == [
            "SIMULATED",
            "PAUSED",
            "PENDING",
            "PENDING",
            "PENDING",
            "PENDING",
        ]


def test_joined_sample_never_overwrites_existing_or_symlink_path(tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    marker = existing / "keep.txt"
    marker.write_text("keep")
    with pytest.raises(Unavailable):
        create_joined_sample(existing)
    assert marker.read_text() == "keep"

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(Unavailable):
        create_joined_sample(link)
    assert not (target / "core.sqlite").exists()


def test_joined_sample_module_command_reports_local_only(tmp_path):
    destination = tmp_path / "from-cli"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mandor.dashboard.joined_sample",
            "--output-dir",
            str(destination),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert "local-only" in result.stdout
    assert all((destination / name).is_file() for name in STORE_NAMES)
