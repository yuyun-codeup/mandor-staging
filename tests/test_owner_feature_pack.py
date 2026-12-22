import importlib
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def pack(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("run_owner_feature_tests")


def test_existing_suites_and_required_witnesses_match_readme(pack):
    doc = (ROOT / "docs/qa/owner-feature-pack.md").read_text(encoding="utf-8")
    for name, feature in pack.FEATURES.items():
        assert f"`{name}`" in doc
        narrow = (feature.single_case,) if feature.single_case is not None else ()
        for filename, witness in (*feature.witnesses, *narrow):
            assert filename in feature.files
            text = (ROOT / "tests" / f"{filename}.py").read_text(encoding="utf-8")
            assert f"def {witness}(" in text
    for name, issues, _ in pack.PENDING:
        assert name and all(f"#{issue}" in doc for issue in issues)


def test_junit_absence_and_skipping_do_not_count_as_success(pack, tmp_path):
    feature = pack.Feature((134,), ("test_example",), (("test_example", "test_required"),))
    path = tmp_path / "report.xml"
    with pytest.raises(pack.PackFailure, match="evidence_missing"):
        pack.check_junit(path, feature)
    for row, failure in (
        ("", "test_inventory_missing_or_unbounded"),
        ('<testcase classname="test_example" name="test_other"/>', "required_evidence_missing"),
        ('<testcase classname="test_example" name="test_required"><skipped/></testcase>',
         "required_test_skipped"),
        ('<testcase classname="test_example" name="test_required"><failure/></testcase>',
         "required_test_failed"),
    ):
        path.write_text(f"<testsuite>{row}</testsuite>", encoding="utf-8")
        with pytest.raises(pack.PackFailure, match=failure):
            pack.check_junit(path, feature)
    path.write_text(
        '<testsuite><testcase classname="test_example" name="test_required[sample]"/></testsuite>',
        encoding="utf-8",
    )
    assert pack.check_junit(path, feature) == 1


def test_dirty_checkout_is_not_attributed_as_success_and_cannot_authorize_release(pack, monkeypatch):
    def fake_git(_root, *arguments):
        return "a" * 40 if arguments[0] == "rev-parse" else "unexpected raw path"

    monkeypatch.setattr(pack, "_git", fake_git)
    run = pack.run_pack(ROOT, {"queue"})
    assert run["setup_error"] == "checkout_not_clean"
    assert run["source_sha"] == "a" * 40 and run["run_id"]
    assert not run["selected_checks_passed"]
    assert not run["implemented_fixture_pack_complete"]
    assert run["release_decision"] == "HOLD"
    assert not run["merge_authorized"] and not run["publish_authorized"]
    assert run["summary"]["skipped"] == len(pack.FEATURES)
    assert "unexpected raw path" not in str(run)
    assert all(gate["status"] == "pending" for gate in run["pending"])


def test_junit_non_utf8_and_xml_declarations_are_rejected_before_parse(pack, tmp_path):
    feature = pack.Feature((134,), ("test_example",), (("test_example", "test_required"),))
    path = tmp_path / "report.xml"
    case = '<testsuite><testcase classname="test_example" name="test_required"/></testsuite>'
    for raw in (
        case.encode("utf-16"),
        case.encode("utf-16-le"),
        ('<?xml version="1.0" encoding="latin-1"?>' + case).encode(),
        ('<!DOCTYPE testsuite [<!ENTITY injected "value">]>' + case).encode(),
    ):
        path.write_bytes(raw)
        with pytest.raises(pack.PackFailure, match="evidence_malformed"):
            pack.check_junit(path, feature)


def test_git_environment_cannot_redirect_sha_or_archive(pack, tmp_path, monkeypatch):
    chosen, foreign, scratch = (tmp_path / name for name in ("chosen", "foreign", "scratch"))

    def initialize(path):
        path.mkdir()
        base = ["git", "-C", str(path)]
        subprocess.run([*base, "init", "-q"], check=True, env=pack._git_env())
        (path / "identity.txt").write_text(path.name, encoding="utf-8")
        subprocess.run([*base, "add", "identity.txt"], check=True, env=pack._git_env())
        subprocess.run(
            [*base, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
             "commit", "--no-gpg-sign", "-qm", "fixture"],
            check=True, env=pack._git_env(),
        )
        return pack._git(path, "rev-parse", "HEAD")

    pinned = initialize(chosen)
    assert initialize(foreign) != pinned
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(foreign))
    scratch.mkdir()
    assert pack._git(chosen, "rev-parse", "HEAD") == pinned
    assert not pack._git(chosen, "status", "--porcelain")
    snapshot = pack._snapshot(chosen, pinned, scratch)
    assert (snapshot / "identity.txt").read_text(encoding="utf-8") == "chosen"


def test_queue_selects_only_one_named_concurrent_driver_witness(pack):
    feature = pack.FEATURES["queue"]
    assert len(pack.FEATURES) == 18 and 139 in feature.issues
    assert feature.single_case == (
        "test_sqlite_contention_driver", "test_short_ci_entrypoint_reports_real_separate_writers_and_recovery",
    )
    targets = pack._pytest_targets(feature)
    assert "tests/test_dispatch_queue.py" in targets
    assert [path for path in targets if "test_sqlite_contention_driver" in path] == [
        "tests/test_sqlite_contention_driver.py::test_short_ci_entrypoint_reports_real_separate_writers_and_recovery"
    ]


def test_junit_rejects_missing_or_expanded_single_case(pack, tmp_path):
    feature = pack.Feature((139,), ("test_example",), (), single_case=("test_example", "test_required"))
    path = tmp_path / "report.xml"

    def evidence(*names):
        entries = "".join(f'<testcase classname="test_example" name="{name}"/>' for name in names)
        path.write_text(f"<testsuite>{entries}</testsuite>", encoding="utf-8")
        return pack.check_junit(path, feature)

    assert evidence("test_required") == 1
    for names in (("test_else",), ("test_required", "test_else"), ("test_required[extra]",)):
        with pytest.raises(pack.PackFailure, match="required_single_case_not_exact"):
            evidence(*names)
