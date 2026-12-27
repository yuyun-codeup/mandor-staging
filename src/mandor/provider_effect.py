"""Last-mile, in-process operator policy guard; never deserialized or configured by a manifest."""

from __future__ import annotations


def check_owner_fence(args) -> None:
    # The standalone provider entry point already enforces its own consent and one-shot
    # reservation. Only canonical orchestration adds this trusted callback.
    hook = getattr(args, "_check_owner_fence", None)
    if hook is not None:
        hook()
