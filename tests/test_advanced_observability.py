from __future__ import annotations

import json

import pytest

from mandor_lab.observability.metrics import ObservabilityMetrics
from mandor_lab.observability.projection import ProjectionConsumer, ProjectionEvent
from mandor_lab.observability.traces import StructuredTraceLog


class Unserializable:
    pass


def event(
    event_id: str,
    sequence: int,
    *,
    state: str = "ready",
    payload: dict[str, object] | None = None,
) -> ProjectionEvent:
    values: dict[str, object] = {"entity_id": "task-1", "state": state}
    if payload:
        values.update(payload)
    return ProjectionEvent(
        event_id=event_id,
        project_id="project-1",
        event_type="task.updated",
        payload=values,
        sequence=sequence,
        correlation_id="corr-1",
    )


def test_metrics_allow_only_bounded_non_secret_labels() -> None:
    metrics = ObservabilityMetrics()
    metrics.record_provider_error(
        provider="github",
        error_class="token=super-secret-value-that-must-not-be-a-label",
    )
    metrics.increment(
        "contention_total",
        labels={"operation": "run", "untrusted_payload": "customer-secret"},
    )

    snapshot = metrics.snapshot().safe_dict()
    encoded = json.dumps(snapshot, sort_keys=True)
    assert "super-secret" not in encoded
    assert "customer-secret" not in encoded
    assert "untrusted_payload" not in encoded
    assert "provider=github" in encoded
    assert "error_class=other" in encoded


def test_structured_trace_redacts_and_bounds_categories() -> None:
    traces = StructuredTraceLog()
    record = traces.emit(
        correlation_id="corr-1",
        operation="untrusted-operation",
        status="untrusted-status",
        payload={"authorization": "Bearer very-secret", "message": "token=raw-secret"},
    )

    safe = record.safe_dict()
    encoded = traces.json_lines()
    assert safe["operation"] == "other"
    assert safe["status"] == "other"
    assert "very-secret" not in encoded
    assert "raw-secret" not in encoded
    with pytest.raises(ValueError):
        traces.emit(correlation_id="secret-token-id", operation="projection", status="failed")


def test_projection_handles_duplicate_out_of_order_and_checkpoint() -> None:
    metrics = ObservabilityMetrics()
    traces = StructuredTraceLog()
    consumer = ProjectionConsumer("operator", metrics=metrics, traces=traces)

    assert consumer.consume(event("event-2", 2, state="running")).status == "buffered"
    applied = consumer.consume(event("event-1", 1))
    assert applied.status == "applied"
    assert consumer.consume(event("event-1", 1)).status == "replayed"
    assert consumer.checkpoint("project-1").sequence == 2
    assert consumer.lag("project-1", head_sequence=2) == 0
    assert consumer.rows("project-1")["task-1"]["state"] == "running"
    assert len(traces.for_correlation("corr-1")) >= 2


def test_projection_rebuild_is_deterministic_and_secret_safe() -> None:
    events = [
        event("event-2", 2, state="running", payload={"api_token": "hidden"}),
        event("event-1", 1),
    ]
    first = ProjectionConsumer("operator")
    first.rebuild(events)
    second = ProjectionConsumer("operator")
    second.rebuild(list(reversed(events)))

    assert first.rows("project-1") == second.rows("project-1")
    encoded = json.dumps(first.rows("project-1"), sort_keys=True)
    assert "hidden" not in encoded


def test_projection_normalizes_unserializable_values_and_recovers_dead_letter() -> None:
    consumer = ProjectionConsumer("operator")
    malformed = event(
        "event-1",
        1,
        payload={"untrusted": Unserializable(), "__projection_error__": True},
    )
    result = consumer.consume(malformed)
    assert result.status == "dead_lettered"
    dead_letters = consumer.dead_letters("project-1")
    assert len(dead_letters) == 1
    assert "Unserializable" not in json.dumps(dead_letters[0], sort_keys=True)

    recovered = consumer.recover_dead_letter(
        dead_letters[0]["dead_letter_id"],
        event("event-1", 1, state="recovered", payload={"untrusted": Unserializable()}),
    )
    assert recovered.status == "recovered"
    rows = consumer.rows("project-1")
    assert rows["task-1"]["state"] == "recovered"
    assert rows["task-1"]["untrusted"] == "<Unserializable>"
    assert consumer.checkpoint("project-1").dead_letter_count == 0


def test_projection_rejects_unsupported_schema_and_reports_lag() -> None:
    with pytest.raises(ValueError):
        ProjectionEvent(
            "event-1",
            "project-1",
            "task.updated",
            {},
            schema_version=2,
        )
    consumer = ProjectionConsumer("operator")
    assert consumer.lag_visibility({"project-1": 3})["project-1"]["lag"] == 3
