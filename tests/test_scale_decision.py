from mandor.scale_decision import (
    ScaleDecision,
    ScaleDecisionEvaluator,
    ScaleWindow,
)


def window(ordinal, **changes):
    data = {
        "series": "writers-2",
        "ordinal": ordinal,
        "operations": 1000,
        "busy_errors": 0,
        "p95_ms": 100,
        "p99_ms": 500,
    }
    data.update(changes)
    return ScaleWindow(**data)


def test_below_threshold_continues_sqlite():
    result = ScaleDecisionEvaluator().evaluate((window(1), window(2)))
    assert result.decision is ScaleDecision.CONTINUE_SQLITE


def test_sustained_threshold_investigates_postgres():
    result = ScaleDecisionEvaluator().evaluate(
        (window(1, p95_ms=300), window(2, p95_ms=300))
    )
    assert result.decision is ScaleDecision.INVESTIGATE_POSTGRES
    assert "p95_at_least_250ms_twice" in result.reasons


def test_gap_is_hold_not_a_scale_decision():
    result = ScaleDecisionEvaluator().evaluate((window(1), window(3)))
    assert result.decision is ScaleDecision.HOLD_MISSING_EVIDENCE
    assert "nonconsecutive_windows" in result.reasons


def test_safety_signal_investigates_immediately():
    result = ScaleDecisionEvaluator().evaluate(
        (window(1), window(2, unresolved_unknown=True))
    )
    assert result.decision is ScaleDecision.INVESTIGATE_POSTGRES
    assert "unresolved_unknown" in result.reasons
