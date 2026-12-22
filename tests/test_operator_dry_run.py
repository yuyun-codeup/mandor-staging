"""Verify the exact operator fixture CLI and its public manifest."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "docs/operations/release-fixture/sample.json"
WINDOWS = "tools/fixtures/sqlite-windows.v1.json"
TOOL = "tools/operator_dry_run.py"
SHA = "1" * 40
ARGS = ["--commit-sha", SHA, "--run-id", "123", "--run-attempt", "2"]


def invoke(root, args=ARGS):
    return subprocess.run(
        [sys.executable, str(root / TOOL), *args],
        check=False,
        capture_output=True,
        timeout=15,
    )


def report_for(root, args=ARGS):
    result = invoke(root, args)
    assert not result.stderr
    assert str(root).encode() not in result.stdout
    assert b"private-operator-note" not in result.stdout
    report = json.loads(result.stdout)
    assert report["schema_version"] == 1
    assert report["evidence_class"] == "automated-local"
    assert report["scope"] == "synthetic-fixture-only"
    assert report["decision"] == "HOLD"
    assert report["staging_evidence"] == "not_evaluated"
    assert report["publish_authorized"] is False
    assert report["hold_reason"] == "operator_staging_evidence_and_sign_off_required"
    assert all(item["limit"] for item in report["checks"].values())
    return result.returncode, report


def test_operator_fixture_happy_path():
    status, report = report_for(ROOT, [*ARGS, "--source", "github-actions"])
    assert status == 0, report
    assert report["fixture_status"] == "pass"
    assert report["provenance"] == {
        "commit_sha": SHA,
        "run_id": "123",
        "run_attempt": "2",
        "source": "github-actions",
    }
    checks = report["checks"]
    assert set(checks) == {
        "config",
        "health",
        "readiness",
        "sqlite_backup_restore",
        "linked_snapshot_restore",
        "project_graph_restore",
        "release_fixture",
        "sqlite_fixture_windows",
    }
    assert all(item["status"] == "pass" for item in checks.values())
    linked = checks["linked_snapshot_restore"]
    assert linked["decision"] == "HOLD"
    assert linked["counts"] == {
        "required_artifacts_verified": 2,
        "required_bytes_verified": 54,
        "audit_records_verified": 2,
        "pending_outbox_verified": 2,
    }
    assert "fixture-artifact" not in json.dumps(linked)
    windows = checks["sqlite_fixture_windows"]
    assert windows["history"] == "consecutive"
    assert "busy_at_least_0_1_percent_twice" in windows["signals"]


@pytest.fixture
def checkout(tmp_path):
    for item in (TOOL, "tools/sqlite_benchmark_evidence.py", RELEASE, WINDOWS):
        target = tmp_path / item
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / item, target)
    return tmp_path


@pytest.mark.parametrize(
    "filename,check,mutation,reason",
    [
        (RELEASE, "release_fixture", "missing", "fixture_missing"),
        (RELEASE, "release_fixture", "malformed", "invalid_json"),
        (RELEASE, "release_fixture", "wrong_class", "invalid_evidence_class"),
        (WINDOWS, "sqlite_fixture_windows", "missing", "fixture_missing"),
        (WINDOWS, "sqlite_fixture_windows", "malformed", "invalid_fixture"),
        (WINDOWS, "sqlite_fixture_windows", "gap", "fixture_history_incomplete"),
    ],
)
def test_missing_or_invalid_fixture_fails_with_hold(checkout, filename, check, mutation, reason):
    path = checkout / filename
    if mutation == "missing":
        path.unlink()
    elif mutation == "malformed":
        path.write_text("private-operator-note", encoding="utf-8")
    else:
        data = json.loads(path.read_bytes())
        if mutation == "wrong_class":
            data["checks"][0]["evidence_class"] = "staging"
        else:
            data["current"]["ordinal"] += 1
        path.write_text(json.dumps(data), encoding="utf-8")
    status, report = report_for(checkout)
    assert status == 1
    assert report["fixture_status"] == "fail"
    assert report["checks"][check]["reason"] == reason
    assert report["checks"][check]["status"] == "fail"
    assert report["checks"]["sqlite_backup_restore"]["status"] == "pass"
    assert not list(checkout.rglob("*.db"))


def test_rejects_paths_and_malformed_metadata_without_reflecting_them(tmp_path):
    db = tmp_path / "private-operator-note.db"
    db.write_bytes(b"untouched")
    for args in ([*ARGS, "--database", str(db)], ["--commit-sha", str(db), *ARGS[2:]]):
        result = invoke(ROOT, args)
        assert result.returncode == 2
        assert result.stdout == b""
        assert result.stderr == b"invalid dry-run arguments\n"
    assert db.read_bytes() == b"untouched"
