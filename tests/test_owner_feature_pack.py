import importlib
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
        for filename, witness in feature.witnesses:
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
