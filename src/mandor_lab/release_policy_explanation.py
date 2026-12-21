"""Read-only synthetic release-policy explanation. No release authorization is representable."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from enum import StrEnum
from io import BytesIO
from typing import BinaryIO, Literal, TypedDict

from mandor_lab.github.provider import Capability
from mandor_lab.project_access import Role, role_allows
from mandor_lab.release_evidence import evaluate as evaluate_check_bundle
from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology, TopologyDrift

_MAX_BYTES = 32_768
_MAX_CHECK_WINDOW = timedelta(hours=1)
_ALIAS = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_HEAD = re.compile(r"[0-9a-f]{40}")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_SCOPE = {"project", "repository", "strategy"}
_FIELDS = {"format", "scope", "heads", "review", "checks", "capabilities", "emergency_brake", "as_of"}
_REQUIRED_CAPABILITIES = {
    "merge": frozenset({Capability.SCM_MERGE.value, Capability.REVIEWED_HEAD_PIN.value}),
    "publish": frozenset({"publisher.publish", Capability.REVIEWED_HEAD_PIN.value}),
}
_DECLARED_CAPABILITIES = frozenset({item.value for item in Capability} | {"publisher.publish"})


class Reason(StrEnum):
    INVALID_INPUT = "invalid_input"
    MANUAL_POLICY = "manual_policy"
    EMERGENCY_BRAKE = "emergency_brake"
    PROJECT_MISMATCH = "project_mismatch"
    REPOSITORY_MISMATCH = "repository_mismatch"
    STRATEGY_MISMATCH = "strategy_mismatch"
    REVIEWED_HEAD_DRIFT = "reviewed_head_drift"
    TARGET_DRIFT = "target_drift"
    REVIEWER_NOT_INDEPENDENT = "reviewer_not_independent"
    REVIEW_ROLE_MISSING = "review_role_missing"
    CHECKS_NOT_PASSED = "checks_not_passed"
    CHECK_EVIDENCE_INVALID = "check_evidence_invalid"
    CHECK_BINDING_MISMATCH = "check_binding_mismatch"
    CHECKS_EXPIRED = "checks_expired"
    CHECK_TIME_INVALID = "check_time_invalid"
    CAPABILITY_MISSING = "capability_missing"
    HUMAN_REVIEW_ONLY = "human_review_only"


class Explanation(TypedDict):
    eligibility: Literal["HOLD", "HUMAN_REVIEW_ONLY"]
    release_decision: Literal["HOLD"]
    merge_authorized: Literal[False]
    publish_authorized: Literal[False]
    reason: str


def _result(reason: Reason) -> Explanation:
    return {
        "eligibility": "HUMAN_REVIEW_ONLY" if reason is Reason.HUMAN_REVIEW_ONLY else "HOLD",
        "release_decision": "HOLD",
        "merge_authorized": False,
        "publish_authorized": False,
        "reason": reason.value,
    }


def _fields(value: object, expected: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() != expected:
        raise ValueError("unexpected fixture fields")
    return value


def _text(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError("unexpected fixture text")
    return value


def _scope(value: object) -> tuple[str, str, str]:
    data = _fields(value, _SCOPE)
    project = _text(data["project"], _ALIAS)
    repository = _text(data["repository"], _ALIAS)
    strategy = data["strategy"]
    if not isinstance(strategy, str) or strategy not in _REQUIRED_CAPABILITIES:
        raise ValueError("unsupported fixture strategy")
    return project, repository, strategy


def _reviewed_heads(heads: object, project: str, repository: str) -> tuple[str, Reason | None]:
    data = _fields(heads, {"reviewed_head", "observed_head", "reviewed_target", "observed_target"})
    reviewed_head = _text(data["reviewed_head"], _HEAD)
    observed_head = _text(data["observed_head"], _HEAD)
    reviewed_target = _text(data["reviewed_target"], _HEAD)
    observed_target = _text(data["observed_target"], _HEAD)
    if reviewed_head != observed_head:
        return reviewed_head, Reason.REVIEWED_HEAD_DRIFT

    def pin(target: str) -> ReviewedTopology:
        return ReviewedTopology(project, "fixture-policy", (
            RepositoryPin(repository, RepositoryRole.PRIMARY, "refs/heads/fixture-target", target),
        ))

    try:
        pin(reviewed_target).plan_reads(pin(observed_target))
    except TopologyDrift:
        return reviewed_head, Reason.TARGET_DRIFT
    return reviewed_head, None


def _review_evidence(review: object) -> Reason | None:
    data = _fields(review, {"author", "reviewer", "role"})
    author, reviewer = (_text(data[k], _ALIAS) for k in ("author", "reviewer"))
    if author == reviewer:
        return Reason.REVIEWER_NOT_INDEPENDENT
    if not isinstance(data["role"], str):
        raise ValueError("unexpected reviewer role")
    try:
        allowed = role_allows(Role(data["role"]), "review")
    except ValueError:
        allowed = False
    return None if allowed else Reason.REVIEW_ROLE_MISSING


def _checks(checks: object, as_of: object, reviewed_head: str) -> Reason | None:
    data = _fields(checks, {"completed_at", "expires_at", "fixture_bundle"})
    current = datetime.fromisoformat(_text(as_of, _TIME))
    completed = datetime.fromisoformat(_text(data["completed_at"], _TIME))
    expires = datetime.fromisoformat(_text(data["expires_at"], _TIME))
    if completed > current or expires <= completed or expires - completed > _MAX_CHECK_WINDOW:
        return Reason.CHECK_TIME_INVALID
    if current >= expires:
        return Reason.CHECKS_EXPIRED

    bundle = data["fixture_bundle"]
    report = evaluate_check_bundle(BytesIO(json.dumps(bundle, separators=(",", ":")).encode("utf-8")))
    if not report["fixture_valid"]:
        if report["reason"] == "binding_mismatch":
            return Reason.CHECK_BINDING_MISMATCH
        if report["reason"] in {"check_not_passed", "required_check_missing"}:
            return Reason.CHECKS_NOT_PASSED
        return Reason.CHECK_EVIDENCE_INVALID
    if bundle["binding"]["commit_sha"] != reviewed_head:
        return Reason.CHECK_BINDING_MISMATCH
    return None


def _capabilities(value: object, strategy: str) -> Reason:
    if not isinstance(value, list) or len(value) > len(_DECLARED_CAPABILITIES):
        raise ValueError("unexpected capability representation")
    declared = set()
    for name in value:
        if not isinstance(name, str) or name not in _DECLARED_CAPABILITIES or name in declared:
            raise ValueError("invalid capability declaration")
        declared.add(name)
    if not _REQUIRED_CAPABILITIES[strategy] <= declared:
        return Reason.CAPABILITY_MISSING
    return Reason.HUMAN_REVIEW_ONLY


def _reason(data: object) -> Reason:
    if not isinstance(data, dict) or data.keys() not in (_FIELDS, _FIELDS | {"policy"}):
        return Reason.INVALID_INPUT
    if data["format"] != "mandor.fixture-release-policy.v1":
        return Reason.INVALID_INPUT
    if "policy" not in data:
        return Reason.MANUAL_POLICY
    policy = data["policy"]
    if isinstance(policy, dict) and policy.get("mode") == "manual":
        return Reason.MANUAL_POLICY if policy.keys() in ({"mode"}, {"mode", "scope"}) else Reason.INVALID_INPUT
    policy = _fields(policy, {"mode", "scope"})
    if policy["mode"] != "optional_dry_run":
        return Reason.INVALID_INPUT
    brake = data["emergency_brake"]
    if brake not in ("engaged", "disengaged", "unavailable"):
        return Reason.INVALID_INPUT
    if brake != "disengaged":
        return Reason.EMERGENCY_BRAKE

    requested, allowed = _scope(data["scope"]), _scope(policy["scope"])
    for actual, expected, mismatch in zip(
        requested, allowed,
        (Reason.PROJECT_MISMATCH, Reason.REPOSITORY_MISMATCH, Reason.STRATEGY_MISMATCH),
        strict=True,
    ):
        if actual != expected:
            return mismatch

    project, repository, strategy = requested
    reviewed_head, drift = _reviewed_heads(data["heads"], project, repository)
    return (
        drift
        or _review_evidence(data["review"])
        or _checks(data["checks"], data["as_of"], reviewed_head)
        or _capabilities(data["capabilities"], strategy)
    )


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate fixture field")
        result[key] = value
    return result


def _reject_nonstandard(_: str) -> None:
    raise ValueError("unexpected JSON constant")


def evaluate(stream: BinaryIO) -> Explanation:
    """Evaluate bounded JSON bytes without reflecting values, time, or exception text."""
    try:
        raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            return _result(Reason.INVALID_INPUT)
        document = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_nonstandard,
        )
        return _result(_reason(document))
    except (OSError, ValueError, RecursionError, TypeError):
        return _result(Reason.INVALID_INPUT)


def main() -> int:
    result = _result(Reason.INVALID_INPUT) if sys.argv[1:] else evaluate(sys.stdin.buffer)
    print(json.dumps(result, sort_keys=True))
    # Exit status is about parse/evaluation validity, never publication eligibility.
    return 2 if result["reason"] == Reason.INVALID_INPUT.value else 0


if __name__ == "__main__":
    raise SystemExit(main())
