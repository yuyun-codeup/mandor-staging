"""Local, provider-neutral policy gate for simulated merge and publish plans.

This module never performs an external merge or publish. It evaluates a bounded
request, records the decision in SQLite, and returns a safe simulation result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

_ALIAS = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
_SHA = re.compile(r"[0-9a-f]{40}")
_RUN = re.compile(r"[1-9][0-9]{0,19}")
_MAX_EVIDENCE_AGE = timedelta(hours=1)
_MAX_RETRIES = 3


class Action(StrEnum):
    MERGE = "merge"
    PUBLISH = "publish"


class GateStatus(StrEnum):
    HOLD = "HOLD"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    SIMULATED = "SIMULATED"


class Reason(StrEnum):
    MANUAL_POLICY = "manual_policy"
    EMERGENCY_BRAKE = "emergency_brake"
    INVALID_INPUT = "invalid_input"
    REVIEWED_HEAD_DRIFT = "reviewed_head_drift"
    TARGET_DRIFT = "target_drift"
    REVIEWER_NOT_INDEPENDENT = "reviewer_not_independent"
    REVIEW_ROLE_MISSING = "review_role_missing"
    CHECKS_NOT_PASSED = "checks_not_passed"
    CHECKS_EXPIRED = "checks_expired"
    CHECK_BINDING_MISMATCH = "check_binding_mismatch"
    CHECK_TIME_INVALID = "check_time_invalid"
    CAPABILITY_MISSING = "capability_missing"
    APPROVAL_MISSING = "approval_missing"
    APPROVAL_BINDING_MISMATCH = "approval_binding_mismatch"
    SIMULATION_APPROVED = "simulation_approved"
    RETRY_LIMIT = "retry_limit"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class PolicyError(ValueError):
    """A malformed or conflicting policy record."""


def _alias(value: str, name: str) -> str:
    if not isinstance(value, str) or _ALIAS.fullmatch(value) is None:
        raise PolicyError(f"invalid_{name}")
    return value


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise PolicyError(f"invalid_{name}")
    return value


def _time(value: str, name: str = "timestamp") -> datetime:
    if not isinstance(value, str):
        raise PolicyError(f"invalid_{name}")
    try:
        normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise PolicyError(f"invalid_{name}") from error
    if parsed.tzinfo is None:
        raise PolicyError(f"invalid_{name}")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class Policy:
    project_id: str
    repository_id: str
    strategy: str
    mode: str = "manual"
    emergency_brake: bool = True
    max_retries: int = 0

    def __post_init__(self) -> None:
        _alias(self.project_id, "project_id")
        _alias(self.repository_id, "repository_id")
        if self.strategy not in {Action.MERGE.value, Action.PUBLISH.value}:
            raise PolicyError("invalid_strategy")
        if self.mode not in {"manual", "optional_dry_run"}:
            raise PolicyError("invalid_policy_mode")
        if not isinstance(self.emergency_brake, bool):
            raise PolicyError("invalid_emergency_brake")
        if not isinstance(self.max_retries, int) or not 0 <= self.max_retries <= _MAX_RETRIES:
            raise PolicyError("invalid_retry_limit")


@dataclass(frozen=True, slots=True)
class CheckEvidence:
    commit_sha: str
    run_id: str
    passed: bool
    completed_at: str
    expires_at: str

    def __post_init__(self) -> None:
        _sha(self.commit_sha, "check_commit")
        if not isinstance(self.run_id, str) or _RUN.fullmatch(self.run_id) is None:
            raise PolicyError("invalid_run_id")
        if not isinstance(self.passed, bool):
            raise PolicyError("invalid_check_result")
        completed = _time(self.completed_at, "completed_at")
        expires = _time(self.expires_at, "expires_at")
        if expires <= completed or expires - completed > _MAX_EVIDENCE_AGE:
            raise PolicyError("invalid_check_window")


@dataclass(frozen=True, slots=True)
class ReviewEvidence:
    author: str
    reviewer: str
    reviewer_role: str = "reviewer"

    def __post_init__(self) -> None:
        _alias(self.author, "review_author")
        _alias(self.reviewer, "reviewer")
        if self.reviewer_role != "reviewer":
            raise PolicyError("review_role_missing")


@dataclass(frozen=True, slots=True)
class Approval:
    approver: str
    reviewed_head: str
    target: str
    approved_at: str

    def __post_init__(self) -> None:
        _alias(self.approver, "approver")
        _sha(self.reviewed_head, "approval_head")
        _sha(self.target, "approval_target")
        _time(self.approved_at, "approved_at")


@dataclass(frozen=True, slots=True)
class GateRequest:
    request_id: str
    action: Action
    policy: Policy
    reviewed_head: str
    observed_head: str
    reviewed_target: str
    observed_target: str
    checks: tuple[CheckEvidence, ...] = ()
    review: ReviewEvidence | None = None
    capabilities: frozenset[str] = frozenset()
    as_of: str = ""
    approval: Approval | None = None
    simulate: bool = True

    def __post_init__(self) -> None:
        _alias(self.request_id, "request_id")
        if not isinstance(self.action, Action):
            raise PolicyError("invalid_action")
        _sha(self.reviewed_head, "reviewed_head")
        _sha(self.observed_head, "observed_head")
        _sha(self.reviewed_target, "reviewed_target")
        _sha(self.observed_target, "observed_target")
        if self.policy.strategy != self.action.value:
            raise PolicyError("strategy_mismatch")
        if not isinstance(self.checks, tuple) or not all(
            isinstance(item, CheckEvidence) for item in self.checks
        ):
            raise PolicyError("invalid_checks")
        if not isinstance(self.capabilities, frozenset) or not all(
            isinstance(item, str) and item for item in self.capabilities
        ):
            raise PolicyError("invalid_capabilities")
        _time(self.as_of, "as_of")

    def payload(self) -> dict[str, Any]:
        value = asdict(self)
        value["action"] = self.action.value
        value["capabilities"] = sorted(self.capabilities)
        value["checks"] = [asdict(item) for item in self.checks]
        return value

    def fingerprint(self) -> str:
        raw = json.dumps(self.payload(), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class GateDecision:
    status: GateStatus
    reason: Reason
    merge_authorized: bool = False
    publish_authorized: bool = False
    retry_count: int = 0
    reconciliation_required: bool = False

    def safe_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "reason": self.reason.value,
            "merge_authorized": False,
            "publish_authorized": False,
            "retry_count": self.retry_count,
            "reconciliation_required": self.reconciliation_required,
        }


_REQUIRED_CAPABILITIES = {
    Action.MERGE: frozenset({"scm.merge", "reviewed_head_pin"}),
    Action.PUBLISH: frozenset({"publisher.publish", "reviewed_head_pin"}),
}


class PolicyEvaluator:
    """Evaluate policy and evidence without invoking an adapter."""

    def evaluate(self, request: GateRequest) -> GateDecision:
        policy = request.policy
        if policy.emergency_brake:
            return GateDecision(GateStatus.HOLD, Reason.EMERGENCY_BRAKE)
        if policy.mode == "manual":
            return GateDecision(GateStatus.HOLD, Reason.MANUAL_POLICY)
        if request.observed_head != request.reviewed_head:
            return GateDecision(GateStatus.HOLD, Reason.REVIEWED_HEAD_DRIFT)
        if request.observed_target != request.reviewed_target:
            return GateDecision(GateStatus.HOLD, Reason.TARGET_DRIFT)
        if request.review is None:
            return GateDecision(GateStatus.HOLD, Reason.REVIEW_ROLE_MISSING)
        if request.review.author == request.review.reviewer:
            return GateDecision(GateStatus.HOLD, Reason.REVIEWER_NOT_INDEPENDENT)
        if request.review.reviewer_role != "reviewer":
            return GateDecision(GateStatus.HOLD, Reason.REVIEW_ROLE_MISSING)
        if not request.checks or any(not item.passed for item in request.checks):
            return GateDecision(GateStatus.HOLD, Reason.CHECKS_NOT_PASSED)
        now = _time(request.as_of, "as_of")
        for check in request.checks:
            completed = _time(check.completed_at, "completed_at")
            if check.commit_sha != request.reviewed_head:
                return GateDecision(GateStatus.HOLD, Reason.CHECK_BINDING_MISMATCH)
            if completed > now or now >= _time(check.expires_at, "expires_at"):
                return GateDecision(GateStatus.HOLD, Reason.CHECK_TIME_INVALID)
        if not _REQUIRED_CAPABILITIES[request.action] <= request.capabilities:
            return GateDecision(GateStatus.HOLD, Reason.CAPABILITY_MISSING)
        approval = request.approval
        if approval is None:
            return GateDecision(GateStatus.APPROVAL_REQUIRED, Reason.APPROVAL_MISSING)
        if (
            approval.reviewed_head != request.reviewed_head
            or approval.target != request.reviewed_target
            or approval.approver in {request.review.author, request.review.reviewer}
        ):
            return GateDecision(GateStatus.HOLD, Reason.APPROVAL_BINDING_MISMATCH)
        if not request.simulate:
            return GateDecision(GateStatus.HOLD, Reason.MANUAL_POLICY)
        return GateDecision(GateStatus.SIMULATED, Reason.SIMULATION_APPROVED)


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    state: str
    retry_count: int
    reason: Reason

    def safe_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "retry_count": self.retry_count,
            "reason": self.reason.value,
        }


class RetryController:
    """Bounded simulation helper; unknown external outcomes never auto-retry."""

    def __init__(self, max_retries: int) -> None:
        if not isinstance(max_retries, int) or not 0 <= max_retries <= _MAX_RETRIES:
            raise PolicyError("invalid_retry_limit")
        self.max_retries = max_retries

    def reconcile(self, outcome: str, retry_count: int) -> ReconciliationResult:
        if outcome not in {"succeeded", "failed", "unknown"}:
            raise PolicyError("invalid_external_outcome")
        if retry_count < 0 or retry_count > self.max_retries:
            return ReconciliationResult("HOLD", retry_count, Reason.RETRY_LIMIT)
        if outcome == "unknown":
            return ReconciliationResult("RECONCILING", retry_count, Reason.RECONCILIATION_REQUIRED)
        return ReconciliationResult(outcome.upper(), retry_count, Reason.SIMULATION_APPROVED)


class PolicyLedger:
    """Durable SQLite ledger for idempotent local/fake policy decisions."""

    def __init__(self, database: str = ":memory:") -> None:
        self.connection = sqlite3.connect(database)
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS policy_decisions (
                request_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                payload TEXT NOT NULL,
                decision TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self.connection.commit()

    def record(self, request: GateRequest, decision: GateDecision) -> GateDecision:
        fingerprint = request.fingerprint()
        row = self.connection.execute(
            "SELECT fingerprint, decision FROM policy_decisions WHERE request_id=?",
            (request.request_id,),
        ).fetchone()
        if row is not None:
            if row[0] != fingerprint:
                raise PolicyError("request_id_payload_conflict")
            data = json.loads(row[1])
            return GateDecision(
                GateStatus(data["status"]),
                Reason(data["reason"]),
                retry_count=int(data.get("retry_count", 0)),
                reconciliation_required=bool(data.get("reconciliation_required", False)),
            )
        payload = json.dumps(decision.safe_dict(), sort_keys=True)
        self.connection.execute(
            "INSERT INTO policy_decisions(request_id,fingerprint,payload,decision,created_at)"
            " VALUES(?,?,?,?,?)",
            (
                request.request_id,
                fingerprint,
                json.dumps(request.payload(), sort_keys=True),
                payload,
                datetime.now(UTC).isoformat(),
            ),
        )
        self.connection.commit()
        return decision

    def get(self, request_id: str) -> GateDecision | None:
        row = self.connection.execute(
            "SELECT decision FROM policy_decisions WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        return GateDecision(
            GateStatus(data["status"]),
            Reason(data["reason"]),
            retry_count=int(data.get("retry_count", 0)),
            reconciliation_required=bool(data.get("reconciliation_required", False)),
        )

    def close(self) -> None:
        self.connection.close()


def demo_request(*, approved: bool = False) -> GateRequest:
    """Build a deterministic, provider-disabled request for CLI and CI smoke tests."""
    head = "a" * 40
    target = "b" * 40
    policy = Policy(
        "fixture-project",
        "fixture-repository",
        Action.PUBLISH.value,
        mode="optional_dry_run" if approved else "manual",
        emergency_brake=not approved,
        max_retries=2,
    )
    review = ReviewEvidence("worker-one", "reviewer-one")
    approval = Approval("owner-one", head, target, "2026-12-24T00:05:00Z") if approved else None
    return GateRequest(
        request_id="fixture-policy-request",
        action=Action.PUBLISH,
        policy=policy,
        reviewed_head=head,
        observed_head=head,
        reviewed_target=target,
        observed_target=target,
        checks=(CheckEvidence(head, "123", True, "2026-12-24T00:00:00Z", "2026-12-24T00:30:00Z"),),
        review=review,
        capabilities=frozenset({"publisher.publish", "reviewed_head_pin"}),
        as_of="2026-12-24T00:10:00Z",
        approval=approval,
        simulate=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mandor.policy_gate")
    parser.add_argument("--approve", action="store_true", help="simulate an independent owner approval")
    args = parser.parse_args(argv)
    request = demo_request(approved=args.approve)
    decision = PolicyEvaluator().evaluate(request)
    print(json.dumps(decision.safe_dict(), sort_keys=True))
    return 0 if decision.status is GateStatus.SIMULATED else 2


if __name__ == "__main__":
    raise SystemExit(main())
