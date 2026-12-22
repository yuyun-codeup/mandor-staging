"""Public CLI behavior and compatibility with the existing fixture entry point."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

from mandor_lab import cli


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", *args],
        cwd=cwd,
        env={**os.environ, "TMPDIR": str(cwd)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_import_does_not_parse_argv_or_load_fixture(tmp_path: Path) -> None:
    probe = _run(
        tmp_path, "-c",
        "import sys; sys.argv = ['mandor', 'invalid']; "
        "import mandor_lab.cli, mandor_lab.__main__; "
        "assert 'mandor_lab.config_rehearsal' not in sys.modules",
    )
    assert (probe.returncode, probe.stdout, probe.stderr) == (0, "", "")
    assert list(tmp_path.iterdir()) == []


def test_help_and_version_use_only_installed_metadata(tmp_path: Path) -> None:
    for args in ([], ["--help"], ["smoke", "--help"]):
        result = _run(tmp_path, "-m", "mandor_lab", *args)
        assert result.returncode == 0, result.stderr
        assert "smoke" in result.stdout and not result.stderr
    result = _run(tmp_path, "-m", "mandor_lab", "--version")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"mandor {metadata.version('mandor-lab')}"
    assert not result.stderr


@pytest.mark.parametrize("args", [
    ["unrecognized-fixture-argument"],
    ["smoke", "--unrecognized-fixture-argument"],
    ["--ver"],
    ["--version", "smoke"],
])
def test_invalid_arguments_have_a_stable_exit_without_echo(tmp_path: Path, args: list[str]) -> None:
    result = _run(tmp_path, "-m", "mandor_lab", *args)
    assert result.returncode == 2 and not result.stdout
    assert "invalid arguments" in result.stderr
    assert "unrecognized-fixture-argument" not in result.stderr
    assert "Traceback" not in result.stderr


def test_smoke_delegates_to_the_existing_disposable_rehearsal(tmp_path: Path) -> None:
    smoke = _run(tmp_path, "-m", "mandor_lab", "smoke")
    legacy = _run(tmp_path, "-m", "mandor_lab.config_rehearsal")
    assert smoke.returncode == 0, smoke.stderr
    assert legacy.returncode == 0, legacy.stderr
    assert not smoke.stderr and not legacy.stderr
    report = json.loads(smoke.stdout)
    assert report == json.loads(legacy.stdout)
    assert report["evidence"] == "synthetic-only"
    assert report["rollback_persisted"] and report["prior_run_pin_preserved"]
    assert report["rollback_audit_records"] == 1
    assert report["release_decision"] == "HOLD" and report["publish_authorized"] is False
    assert list(tmp_path.iterdir()) == []


def test_fixture_failure_has_no_partial_report_or_raw_diagnostic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from mandor_lab import config_rehearsal

    def fail() -> dict:
        raise RuntimeError("private diagnostic marker")

    monkeypatch.setattr(config_rehearsal, "rehearse", fail)
    assert cli.main(["smoke"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert captured.err == "mandor: synthetic configuration smoke failed; release remains HOLD\n"


def test_version_error_has_no_fallback_or_raw_diagnostic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def missing(name: str) -> str:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(cli.metadata, "version", missing)
    monkeypatch.setitem(sys.modules, "mandor_lab.config_rehearsal", None)
    assert cli.main(["--version"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert captured.err == "mandor: installed package metadata unavailable\n"
