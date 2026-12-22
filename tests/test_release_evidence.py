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


def _nested_json(depth: int) -> bytes:
    # Alternate objects and arrays; every wrapper counts as one container.
    raw = b"0"
    for index in range(depth):
        raw = b'{"x":' + raw + b"}" if index % 2 else b"[" + raw + b"]"
    return raw


@pytest.mark.parametrize("depth,reason", [
    (15, "invalid_bundle"), (16, "invalid_bundle"), (17, "invalid_json"),
])
def test_depth_budget_is_inclusive_for_objects_and_arrays(depth, reason):
    assert run(_nested_json(depth)) == (1, expected(reason))


def test_quoted_delimiters_and_escapes_do_not_count_as_containers():
    data = json.loads(SAMPLE.read_bytes())
    # Includes escaped quotes, even/odd backslash runs, and literal delimiters.
    data["format"] = 'private-note " \\" \\\\ [ { ' * 20 + " ] } " + "\\"
    assert run(json.dumps(data).encode()) == (1, expected("unsupported_format"))
    # A Unicode-escaped quote or brace is not a structural token either.
    raw = b'{"text":"' + br'\u0022\u007b\u005b' * 20 + b'"}'
    assert run(raw) == (1, expected("invalid_bundle"))


def test_escaped_backslash_at_string_end_does_not_hide_following_containers():
    key = json.dumps("private-note-" + "\\" * 3).encode()
    # The outer object counts as one level, even after a key ending in backslashes.
    raw = b"{" + key + b":" + _nested_json(16) + b"}"
    assert run(raw) == (1, expected("invalid_json"))


@pytest.mark.parametrize("raw", [
    br'{"name":1,"\u006eame":2}',
    b'{"text":"private-note-\xff"}',
    b'{"text":"private-note", "items":[}',
    b'["private-note' + b"\\",
])
def test_malformed_syntax_or_duplicate_decoded_keys_stays_redacted(raw):
    assert run(raw) == (1, expected("invalid_json"))


def test_byte_budget_still_precedes_structure_checks():
    sample = SAMPLE.read_bytes()
    limit = 16 * 1024
    assert run(sample.ljust(limit)) == (0, expected("fixture_complete"))
    assert run(_nested_json(17).ljust(limit + 1)) == (1, expected("bundle_too_large"))
