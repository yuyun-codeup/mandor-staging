import pytest

from mandor_lab.rate_window import FixtureRateWindows, RateDecision, RateWindowPolicy


def test_denials_do_not_consume_or_extend_windows_and_projects_are_independent():
    now = 7
    policy = RateWindowPolicy(capacity=3, seconds=10)
    limiter = FixtureRateWindows({"alpha": policy, "beta": policy}, lambda: now)

    assert limiter.consume("alpha", 2) == RateDecision(True, "accepted", 1)
    assert limiter.consume("alpha", 2) == RateDecision(False, "rate_limit_exceeded", 1)
    assert limiter.consume("alpha") == RateDecision(True, "accepted", 0)
    assert limiter.consume("beta", 3) == RateDecision(True, "accepted", 0)
    now = 9
    for _ in range(100):
        assert limiter.consume("alpha") == RateDecision(False, "rate_limit_exceeded", 0)
    now = 10
    assert limiter.consume("alpha", 3) == RateDecision(True, "accepted", 0)
    assert limiter.consume("beta", 2) == RateDecision(True, "accepted", 1)


def test_rewound_clock_fails_closed_and_does_not_reset_usage():
    now = 20
    limiter = FixtureRateWindows({"alpha": RateWindowPolicy(2, 10)}, lambda: now)
    assert limiter.consume("alpha").remaining == 1
    now = 19
    assert limiter.consume("alpha") == RateDecision(False, "invalid_clock", 0)
    now = 20
    assert limiter.consume("alpha") == RateDecision(True, "accepted", 0)
    now = 1000
    assert limiter.consume("alpha", 2) == RateDecision(True, "accepted", 0)


def test_unknown_project_is_never_registered_and_zero_capacity_is_valid():
    config = {"blocked": RateWindowPolicy(0, 1)}
    limiter = FixtureRateWindows(config, lambda: 0)
    config["unknown"] = RateWindowPolicy(100, 1)
    assert limiter.consume("unknown") == RateDecision(False, "unknown_project", 0)
    assert limiter.consume("blocked") == RateDecision(False, "rate_limit_exceeded", 0)


@pytest.mark.parametrize(("capacity", "seconds"), [(True, 5), (-1, 5), (3, 0), (3, 1.5)])
def test_invalid_policy(capacity, seconds):
    with pytest.raises(ValueError, match="invalid_rate_window_policy"):
        RateWindowPolicy(capacity, seconds)


@pytest.mark.parametrize("units", [0, -1, False, 2.5])
def test_invalid_units_leave_budget_unchanged(units):
    limiter = FixtureRateWindows({"alpha": RateWindowPolicy(1, 60)}, lambda: 0)
    with pytest.raises(ValueError, match="invalid_rate_units"):
        limiter.consume("alpha", units)
    assert limiter.consume("alpha").allowed


@pytest.mark.parametrize("bad_tick", [-1, False, 1.5])
def test_invalid_clock_never_consumes_budget(bad_tick):
    ticks = iter([bad_tick, 5])
    limiter = FixtureRateWindows({"alpha": RateWindowPolicy(1, 10)}, lambda: next(ticks))
    assert limiter.consume("alpha") == RateDecision(False, "invalid_clock", 0)
    assert limiter.consume("alpha").allowed
