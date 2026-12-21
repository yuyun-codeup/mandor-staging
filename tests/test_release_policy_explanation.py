import copy
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import pytest

from mandor_lab.release_policy_explanation import Reason, evaluate

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs/operations/release-policy-fixture/review-only.json"


@pytest.fixture
def example():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def explain(document):
    return evaluate(BytesIO(json.dumps(document).encode("utf-8")))


def assert_hold(result, reason, *, review_only=False):
    assert result == {
        "eligibility": "HUMAN_REVIEW_ONLY" if review_only else "HOLD",
        "release_decision": "HOLD",
        "merge_authorized": False,
        "publish_authorized": False,
        "reason": reason,
    }
    assert result["reason"] in {item.value for item in Reason}


def test_missing_and_manual_policy_never_promote_even_with_all_other_checks_valid(example):
    example.pop("policy")
    assert_hold(explain(example), "manual_policy")
    example["policy"] = {"mode": "manual", "scope": example["scope"]}
    assert_hold(explain(example), "manual_policy")
    example["policy"] = {"mode": "manual"}
    assert_hold(explain(example), "manual_policy")


def test_all_checks_pass_for_merge_and_publish_only_means_human_review(example):
    assert_hold(explain(example), "human_review_only", review_only=True)
    assert json.dumps(explain(example), sort_keys=True) == json.dumps(explain(example), sort_keys=True)
    example["scope"]["strategy"] = "publish"
    example["policy"]["scope"]["strategy"] = "publish"
    assert_hold(explain(example), "capability_missing")
    example["capabilities"] = ["publisher.publish", "scm.reviewed_head_pin"]
    assert_hold(explain(example), "human_review_only", review_only=True)


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("project", "fixture-other", "project_mismatch"),
    ("repository", "fixture-other", "repository_mismatch"),
    ("strategy", "publish", "strategy_mismatch"),
])
def test_only_opted_in_project_repository_strategy_is_reviewable(example, field, value, reason):
    example["scope"][field] = value
    assert_hold(explain(example), reason)


@pytest.mark.parametrize(("field", "reason"), [
    ("observed_head", "reviewed_head_drift"),
    ("observed_target", "target_drift"),
])
def test_reviewed_head_and_target_are_independently_pinned(example, field, reason):
    example["heads"][field] = "c" * 40
    assert_hold(explain(example), reason)


@pytest.mark.parametrize(("review", "reason"), [
    ({"author": "fixture-author", "reviewer": "fixture-author", "role": "reviewer"},
     "reviewer_not_independent"),
    ({"author": "fixture-author", "reviewer": "fixture-worker", "role": "worker"},
     "review_role_missing"),
])
def test_reviewer_needs_independence_and_appropriate_role(example, review, reason):
    example["review"] = review
    assert_hold(explain(example), reason)


@pytest.mark.parametrize(("mutation", "reason"), [
    ("failing", "checks_not_passed"),
    ("missing", "checks_not_passed"),
    ("wrong_run", "check_binding_mismatch"),
    ("different_candidate_head", "check_binding_mismatch"),
    ("missing_bundle", "check_evidence_invalid"),
    ("expiry_boundary", "checks_expired"),
    ("stale", "checks_expired"),
    ("future_completion", "check_time_invalid"),
    ("excessive_window", "check_time_invalid"),
])
def test_checks_are_bound_and_recent(example, mutation, reason):
    wrapper = example["checks"]
    bundle = wrapper["fixture_bundle"]
    if mutation == "failing":
        bundle["checks"][0]["result"] = "fail"
    elif mutation == "missing":
        bundle["checks"].pop()
    elif mutation == "wrong_run":
        bundle["checks"][0]["binding"]["run_id"] = "2000"
    elif mutation == "different_candidate_head":
        bundle["binding"]["commit_sha"] = "c" * 40
        for item in bundle["checks"]:
            item["binding"]["commit_sha"] = "c" * 40
    elif mutation == "missing_bundle":
        wrapper["fixture_bundle"] = None
    elif mutation == "expiry_boundary":
        example["as_of"] = wrapper["expires_at"]
    elif mutation == "stale":
        example["as_of"] = "2026-01-15T10:30:01Z"
    elif mutation == "future_completion":
        example["as_of"] = "2026-01-15T09:59:59Z"
    else:
        wrapper["expires_at"] = "2026-01-15T11:00:01Z"
    assert_hold(explain(example), reason)


@pytest.mark.parametrize("missing", ["scm.merge", "scm.reviewed_head_pin"])
def test_missing_capability_holds(example, missing):
    example["capabilities"].remove(missing)
    assert_hold(explain(example), "capability_missing")


@pytest.mark.parametrize("brake", ["engaged", "unavailable"])
def test_emergency_brake_holds_even_with_otherwise_complete_inputs(example, brake):
    example["emergency_brake"] = brake
    assert_hold(explain(example), "emergency_brake")


def test_unrecognized_enablement_fields_and_unsafe_values_are_not_reflected(example):
    for field, value in (
        ("authorization", {"token": "private-value"}),
        ("production_enablement", True),
        ("override", "allow-publish"),
    ):
        data = copy.deepcopy(example)
        data["policy"][field] = value
        result = explain(data)
        assert_hold(result, "invalid_input")
        assert field not in json.dumps(result)
        assert "private-value" not in json.dumps(result)
    example["review"]["reviewer"] = "secret=should-not-be-in-output"
    assert_hold(explain(example), "invalid_input")


@pytest.mark.parametrize("blob", (
    b'{"format":"secret-value","format":"collision"}',
    b'{"other":NaN}',
    b"\xFF",
    b"[" * 9_000,
    b" " * 32_769,
))
def test_invalid_stdin_is_bounded_without_reflecting_input(blob):
    assert_hold(evaluate(BytesIO(blob)), "invalid_input")


def test_actual_owner_entry_is_read_only_and_never_has_a_go_flag():
    argv = [sys.executable, "-m", "mandor_lab.release_policy_explanation"]
    command = subprocess.run(argv, input=FIXTURE.read_bytes(), capture_output=True, check=True, timeout=10)
    assert not command.stderr
    assert_hold(json.loads(command.stdout), "human_review_only", review_only=True)
    rejected = subprocess.run(
        [*argv, "--enable-production"], input=FIXTURE.read_bytes(), capture_output=True, check=False,
        timeout=10,
    )
    assert rejected.returncode == 2
    assert_hold(json.loads(rejected.stdout), "invalid_input")
    assert b"--enable-production" not in rejected.stdout + rejected.stderr
