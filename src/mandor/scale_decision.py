"""Pure scale decision evaluator for bounded local measurement windows."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise


class ScaleDecision(StrEnum):
    CONTINUE_SQLITE = "continue_sqlite"
    INVESTIGATE_POSTGRES = "investigate_postgres"
    HOLD_MISSING_EVIDENCE = "hold_missing_evidence"


@dataclass(frozen=True, slots=True)
class ScaleWindow:
    series: str
    ordinal: int
    operations: int
    busy_errors: int
    p95_ms: float
    p99_ms: float
    duplicate_mutation: bool = False
    unresolved_unknown: bool = False
    unbounded_wal: bool = False
    failed_checkpoint: bool = False
    evidence_class: str = "synthetic-only"

    def __post_init__(self) -> None:
        if not isinstance(self.series, str) or not self.series.strip():
            raise ValueError("series is required")
        if type(self.ordinal) is not int or self.ordinal < 0:
            raise ValueError("ordinal must be non-negative")
        if type(self.operations) is not int or self.operations <= 0:
            raise ValueError("operations must be positive")
        if type(self.busy_errors) is not int or not 0 <= self.busy_errors <= self.operations:
            raise ValueError("busy_errors is out of bounds")
        if self.p95_ms < 0 or self.p99_ms < 0 or self.p95_ms > self.p99_ms:
            raise ValueError("latencies must be ordered and non-negative")
        if any(
            type(flag) is not bool
            for flag in (
                self.duplicate_mutation,
                self.unresolved_unknown,
                self.unbounded_wal,
                self.failed_checkpoint,
            )
        ):
            raise ValueError("failure flags must be booleans")
        if self.evidence_class not in {"synthetic-only", "automated-local"}:
            raise ValueError("evidence_class must be local or synthetic")


@dataclass(frozen=True, slots=True)
class ScaleDecisionResult:
    decision: ScaleDecision
    reasons: tuple[str, ...]
    history: str
    evidence_class: str = "synthetic-only"

    def safe_dict(self) -> dict[str, object]:
        return {
            "decision": self.decision.value,
            "reasons": list(self.reasons),
            "history": self.history,
            "evidence_class": self.evidence_class,
            "not_staging_evidence": True,
            "release_authorized": False,
            "scale_authorized": False,
        }


class ScaleDecisionEvaluator:
    """Evaluate only complete, consecutive local windows."""

    def evaluate(self, windows: Sequence[ScaleWindow]) -> ScaleDecisionResult:
        if not windows:
            return ScaleDecisionResult(
                ScaleDecision.HOLD_MISSING_EVIDENCE, ("missing_window",), "missing"
            )
        if len(windows) > 128:
            raise ValueError("at most 128 windows are accepted")
        evidence = (
            "synthetic-only"
            if any(window.evidence_class == "synthetic-only" for window in windows)
            else "automated-local"
        )
        first = windows[0]
        if any(window.series != first.series for window in windows):
            return ScaleDecisionResult(
                ScaleDecision.HOLD_MISSING_EVIDENCE,
                ("different_series",),
                "different_series",
                evidence,
            )
        for previous, current in pairwise(windows):
            if current.ordinal != previous.ordinal + 1:
                return ScaleDecisionResult(
                    ScaleDecision.HOLD_MISSING_EVIDENCE,
                    ("nonconsecutive_windows",),
                    "nonconsecutive",
                    evidence,
                )
        failure_reasons = []
        for window in windows:
            if window.duplicate_mutation:
                failure_reasons.append("duplicate_mutation")
            if window.unresolved_unknown:
                failure_reasons.append("unresolved_unknown")
            if window.unbounded_wal:
                failure_reasons.append("unbounded_wal")
            if window.failed_checkpoint:
                failure_reasons.append("failed_checkpoint")
        if failure_reasons:
            return ScaleDecisionResult(
                ScaleDecision.INVESTIGATE_POSTGRES,
                tuple(dict.fromkeys(failure_reasons)),
                "consecutive",
                evidence,
            )
        if len(windows) < 2:
            return ScaleDecisionResult(
                ScaleDecision.HOLD_MISSING_EVIDENCE,
                ("need_two_consecutive_windows",),
                "single",
                evidence,
            )
        previous, current = windows[-2:]
        reasons = []
        if all(item.busy_errors * 1000 >= item.operations for item in (previous, current)):
            reasons.append("busy_at_least_0_1_percent_twice")
        if all(item.p95_ms >= 250 for item in (previous, current)):
            reasons.append("p95_at_least_250ms_twice")
        if all(item.p99_ms >= 1000 for item in (previous, current)):
            reasons.append("p99_at_least_1s")
        decision = (
            ScaleDecision.INVESTIGATE_POSTGRES
            if reasons
            else ScaleDecision.CONTINUE_SQLITE
        )
        return ScaleDecisionResult(decision, tuple(reasons), "consecutive", evidence)
