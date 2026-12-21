"""Exercise the installed release evidence CLI via stdin, including failure paths."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "docs/operations/release-fixture/sample.json"


def run(raw, *args):
    completed = subprocess.run(
        [sys.executable, "-m", "mandor_lab.release_evidence", *args],
        input=raw,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert not completed.stderr
    return completed.returncode, json.loads(completed.stdout)


def expected(reason):
    return {
        "release_decision": "HOLD",
        "publish_authorized": False,
        "fixture_valid": reason == "fixture_complete",
        "reason": reason,
    }


def test_documented_fixture_is_valid_but_never_authorizes():
    assert run(SAMPLE.read_bytes()) == (0, expected("fixture_complete"))


@pytest.mark.parametrize(
    "case,reason",
    [
        ("empty", "required_check_missing"),
        ("missing", "required_check_missing"),
        ("duplicate", "duplicate_check"),
        ("mixed", "invalid_evidence_class"),
        ("pilot", "invalid_evidence_class"),
        ("candidate", "binding_mismatch"),
        ("commit_sha", "binding_mismatch"),
        ("run_id", "binding_mismatch"),
        ("failed", "check_not_passed"),
        ("metadata", "invalid_check"),
        ("raw", "invalid_check"),
        ("bad_sha", "invalid_binding"),
        ("bad_run", "invalid_binding"),
        ("bad_candidate", "invalid_binding"),
        ("bad_name", "invalid_check"),
        ("too_many", "invalid_checks"),
        ("bad_format", "unsupported_format"),
    ],
)
def test_rejects_evidence_without_reflecting_input(case, reason):
    data = json.loads(SAMPLE.read_text())
    checks = data["checks"]
    row = checks[-1]
    if case == "empty":
        checks.clear()
    elif case == "missing":
        checks.pop()
    elif case == "duplicate":
        checks.append(row)
    elif case in {"mixed", "pilot"}:
        row["evidence_class"] = "staging" if case == "mixed" else "provider-pilot"
    elif case in {"candidate", "commit_sha", "run_id"}:
        row["binding"][case] = {"candidate": "fixture-other", "commit_sha": "b" * 40,
                                "run_id": "2002"}[case]
    elif case == "failed":
        row["result"] = "fail"
    elif case in {"metadata", "raw"}:
        row[case] = "private-operator-field"
    elif case in {"bad_sha", "bad_run", "bad_candidate"}:
        key = {"bad_sha": "commit_sha", "bad_run": "run_id", "bad_candidate": "candidate"}[case]
        data["binding"][key] = "private-operator-field"
    elif case == "bad_name":
        row["check"] = ["not-a-name"]
    elif case == "too_many":
        checks.extend([row] * 3)
    elif case == "bad_format":
        data["format"] = "unknown"
    assert run(json.dumps(data).encode()) == (1, expected(reason))


@pytest.mark.parametrize(
    "raw,reason",
    [
        (b"", "invalid_json"),
        (b'{"format": 1, "format": 2}', "invalid_json"),
        (b"[" * 2000 + b"]" * 2000, "invalid_json"),
        (b"invalid-operator-field", "invalid_json"),
        (b"n" * 16385, "bundle_too_large"),
        (b"{}", "invalid_bundle"),
        (b"null", "invalid_bundle"),
        (b"[1, 2]", "invalid_bundle"),
    ],
)
def test_rejects_malformed_input(raw, reason):
    assert run(raw) == (1, expected(reason))


def test_does_not_echo_or_open_command_line_arguments():
    assert run(b"", "private-operator-field") == (1, expected("unexpected_arguments"))


def test_all_optional_checks_are_bound_and_can_pass():
    data = json.loads(SAMPLE.read_text())
    for check in ("browser", "contract"):
        data["checks"].append(dict(data["checks"][0], check=check))
    assert run(json.dumps(data).encode()) == (0, expected("fixture_complete"))
