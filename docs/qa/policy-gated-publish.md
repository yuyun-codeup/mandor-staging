# Policy-gated merge and publish simulation

Issue #30 is implemented as a provider-neutral local/fake policy gate. It does not call GitHub, an SCM, a publisher, a provider, or a deployment target.

## What is enforced

- The default policy is `manual` with the emergency brake engaged.
- `optional_dry_run` still requires an independent reviewer and a separate owner approval, bound to the reviewed head and target.
- A changed reviewed head or target, expired/future CI evidence, missing capability, reviewer-role mismatch, or missing approval returns `HOLD` or `APPROVAL_REQUIRED`.
- A successful simulation returns `SIMULATED`, while both `merge_authorized` and `publish_authorized` remain `false`.
- Unknown external outcomes are `RECONCILING`; retries are bounded and never silently replay an external side effect.
- `PolicyLedger` stores request fingerprints and decisions in SQLite. Replaying the same request is idempotent; reusing its ID with a different payload is a conflict.

## Run it with uv

~~~~sh
uv run --locked python -m mandor.policy_gate
uv run --locked python -m mandor.policy_gate --approve
uv run --locked pytest tests/test_policy_gate.py
uv run --locked ruff check src/mandor/policy_gate.py tests/test_policy_gate.py
~~~~

The first command intentionally exits with `2` because the synthetic policy is still on `HOLD`. The approval command demonstrates the safe `SIMULATED` state. Neither command performs a merge or publish.

This fixture evidence is not staging evidence and cannot authorize a release. Real provider pilots remain behind issues #12, #13, #36, and #53.
