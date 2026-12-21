from dataclasses import replace

import pytest

from mandor_lab.fixture_window_signals import FixtureWindow, classify_fixture_pair


BASE = FixtureWindow(
    series="fake-4-writers", ordinal=1, operations=1000, busy_errors=1,
    p95_us=250_000, p99_us=999_999, duplicate_mutation=False,
    unresolved_unknown=False, unbounded_wal=False, failed_checkpoint=False,
)
NEXT = replace(BASE, ordinal=2)
SUSTAINED = ("busy_at_least_0_1_percent_twice", "p95_at_least_250ms_twice")


def test_exact_sustained_boundaries_use_two_windows_not_pooled_counts():
    result = classify_fixture_pair(BASE, NEXT)
    assert (result.evidence_class, result.history, result.signals) == (
        "synthetic-only", "consecutive", SUSTAINED,
    )
    old = replace(BASE, operations=1001, p95_us=249_999)
    high = replace(NEXT, busy_errors=5, p95_us=500_000)
    assert classify_fixture_pair(old, high).signals == ()
    assert classify_fixture_pair(replace(BASE, busy_errors=0), NEXT).signals == (SUSTAINED[1],)
    assert classify_fixture_pair(BASE, replace(NEXT, p95_us=249_999)).signals == (SUSTAINED[0],)


@pytest.mark.parametrize(("prior", "history"), [
    (None, "missing_previous"),
    (replace(BASE, ordinal=0), "nonconsecutive"),
    (NEXT, "nonconsecutive"),
    (replace(BASE, series="fake-8-writers"), "different_series"),
])
def test_incomplete_history_preserves_immediate_signals_only(prior, history):
    incident = replace(NEXT, p99_us=1_000_000, duplicate_mutation=True,
                       unresolved_unknown=True, unbounded_wal=True, failed_checkpoint=True)
    result = classify_fixture_pair(prior, incident)
    assert result.history == history
    assert result.signals == (
        "p99_at_least_1s", "duplicate_mutation", "unresolved_unknown", "unbounded_wal",
        "failed_checkpoint",
    )


def test_missing_current_does_not_repeat_an_old_incident():
    result = classify_fixture_pair(replace(BASE, unbounded_wal=True), None)
    assert result.history == "missing_current"
    assert result.signals == ()


@pytest.mark.parametrize("changes", [
    {"operations": 0}, {"busy_errors": 1001}, {"busy_errors": -1}, {"ordinal": True},
    {"p99_us": 249_999}, {"series": " "}, {"unresolved_unknown": None},
])
def test_invalid_or_unknown_observations_are_not_treated_as_zero(changes):
    with pytest.raises(ValueError):
        replace(BASE, **changes)
