"""Pure provisional signal checks for synthetic five-minute SQLite window fixtures.

A series identifies one unchanged rehearsal setup, including writer count and command mix.
An ordinal is the index of a non-overlapping five-minute slot within that series.
These checks classify aggregates, not actual staging evidence or readiness.
"""

from dataclasses import dataclass
from typing import ClassVar


@dataclass(frozen=True, slots=True)
class FixtureWindow:
    series: str
    ordinal: int
    operations: int
    busy_errors: int
    p95_us: int
    p99_us: int
    duplicate_mutation: bool
    unresolved_unknown: bool
    unbounded_wal: bool
    failed_checkpoint: bool

    def __post_init__(self) -> None:
        if not isinstance(self.series, str) or not self.series.strip():
            raise ValueError("missing fixture series")
        for count in (self.ordinal, self.operations, self.busy_errors, self.p95_us, self.p99_us):
            if type(count) is not int or count < 0:
                raise ValueError("expected nonnegative integer aggregates")
        if self.operations == 0 or self.busy_errors > self.operations or self.p95_us > self.p99_us:
            raise ValueError("inconsistent fixture aggregates")
        flags = (self.duplicate_mutation, self.unresolved_unknown, self.unbounded_wal)
        if any(type(flag) is not bool for flag in (*flags, self.failed_checkpoint)):
            raise ValueError("expected explicit boolean observations")


@dataclass(frozen=True, slots=True)
class FixtureSignals:
    evidence_class: ClassVar[str] = "synthetic-only"
    history: str
    signals: tuple[str, ...]


def classify_fixture_pair(
    previous: FixtureWindow | None, current: FixtureWindow | None
) -> FixtureSignals:
    """Report signals ending at current; gaps never count as sustained breaches.

    Missing aggregates cannot be filled with zero: use None for an unavailable window.
    Empty signals do not imply that SQLite, recovery latency, or a release is approved.
    """
    if current is None:
        return FixtureSignals("missing_current", ())

    reasons = [
        name for name, present in (
            ("p99_at_least_1s", current.p99_us >= 1_000_000),
            ("duplicate_mutation", current.duplicate_mutation),
            ("unresolved_unknown", current.unresolved_unknown),
            ("unbounded_wal", current.unbounded_wal),
            ("failed_checkpoint", current.failed_checkpoint),
        ) if present
    ]
    if previous is None:
        history = "missing_previous"
    elif previous.series != current.series:
        history = "different_series"
    elif previous.ordinal + 1 != current.ordinal:
        history = "nonconsecutive"
    else:
        history = "consecutive"
        pair = (previous, current)
        if all(window.busy_errors * 1000 >= window.operations for window in pair):
            reasons.append("busy_at_least_0_1_percent_twice")
        if all(window.p95_us >= 250_000 for window in pair):
            reasons.append("p95_at_least_250ms_twice")
    return FixtureSignals(history, tuple(reasons))
