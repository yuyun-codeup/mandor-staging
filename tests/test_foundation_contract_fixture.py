import json
from pathlib import Path


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "foundation_contract_v1.json"


def load_contract() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_foundation_contract_uses_flat_event_aggregate_fields() -> None:
    event = load_contract()["event_envelope"]
    assert "aggregate_type" in event["required_fields"]
    assert "aggregate_id" in event["required_fields"]
    assert "aggregate_version" in event["required_fields"]


def test_foundation_contract_freezes_attempt_unknown_path() -> None:
    attempt_states = load_contract()["states"]["attempt"]
    assert attempt_states == [
        "pending",
        "dispatching",
        "dispatched",
        "running",
        "succeeded",
        "failed",
        "timed_out",
        "cancelled",
        "unknown",
        "reconciling",
    ]


def test_foundation_contract_enforces_idempotency_and_outbox_invariants() -> None:
    contract = load_contract()
    assert contract["idempotency"]["same_key_different_payload"] == "conflict"
    assert contract["outbox"]["state_mutation_and_event_are_atomic"] is True
    assert contract["outbox"]["side_effect_before_commit"] is False


def test_foundation_contract_keeps_core_provider_free() -> None:
    defaults = load_contract()["v1_defaults"]
    assert defaults["provider_mode"] == "fake_or_local_only"
    assert defaults["network_required_for_core_tests"] is False
