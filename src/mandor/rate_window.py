"""Serial fixture policy for per-project fixed windows; not an authorization service."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass


def _integer(value: int, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


@dataclass(frozen=True)
class RateWindowPolicy:
    """At most capacity units in each aligned window [start, start + seconds)."""

    capacity: int
    seconds: int

    def __post_init__(self) -> None:
        if not _integer(self.capacity, 0) or not _integer(self.seconds, 1):
            raise ValueError("invalid_rate_window_policy")


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    reason: str
    remaining: int


class FixtureRateWindows:
    """A bounded set of trusted project bindings with an injected monotonic seconds clock.

    No request creates a binding. One counter per configured project, no event history.
    The caller supplies an already authorized project; decisions are not grants of access.
    """

    def __init__(self, policies: Mapping[str, RateWindowPolicy], clock: Callable[[], int]):
        self._policies = dict(policies)
        for project, policy in self._policies.items():
            if not isinstance(project, str) or not project or project != project.strip():
                raise ValueError("invalid_project_binding")
            if not isinstance(policy, RateWindowPolicy):
                raise TypeError("expected_rate_window_policy")
        self._clock = clock
        self._buckets: dict[str, tuple[int, int]] = {}
        self._last_tick: int | None = None

    def consume(self, project: str, units: int = 1) -> RateDecision:
        if not _integer(units, 1):
            raise ValueError("invalid_rate_units")
        policy = self._policies.get(project)
        if policy is None:
            return RateDecision(False, "unknown_project", 0)
        now = self._clock()
        if not _integer(now, 0) or (self._last_tick is not None and now < self._last_tick):
            return RateDecision(False, "invalid_clock", 0)
        self._last_tick = now
        window = now // policy.seconds
        previous, used = self._buckets.get(project, (window, 0))
        remaining = policy.capacity - (used if previous == window else 0)
        if units > remaining:
            return RateDecision(False, "rate_limit_exceeded", remaining)
        self._buckets[project] = (window, policy.capacity - remaining + units)
        return RateDecision(True, "accepted", remaining - units)
