"""Pinned upstream import compatibility and negative coverage for the strict data subset."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from mandor.specify import SpecifyError, import_workflow

FIXTURE = Path(__file__).parent / "fixtures" / "specify" / "workflow.yml"
ORIGINAL_SHA256 = "dc0409237d62f267b2d496022cbafadb1fcebe2c1335127fead51dbcd5acbd84"


def doc(steps: list[dict], **headers: object) -> str:
    return json.dumps({"schema_version": "1.0", "workflow": {
        "id": "test-plan", "name": "Test plan", "version": "1.2.3", **headers}, "steps": steps})


def test_official_pinned_unmodified_sdd_and_canonical_roundtrip() -> None:
    raw = FIXTURE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == ORIGINAL_SHA256
    obj = import_workflow(raw)
    assert (obj.workflow_id, obj.version) == ("speckit", "1.0.2")
    assert [s.id for s in obj.steps] == [
        "specify", "review-spec", "plan", "review-plan", "tasks", "implement"]
    assert [s.action for s in obj.steps] == [
        "speckit.specify", "human-review", "speckit.plan", "human-review",
        "speckit.tasks", "speckit.implement"]
    assert import_workflow(obj.export_json()) == obj
    assert obj.fingerprint == "8a89928b9564fe3ff9edc3fc574e7209894a0c79dd1ebffe3e93f5f7747c8ba5"
    assert import_workflow(b"# Different source presentation\n" + raw).fingerprint == obj.fingerprint
    assert "Describe what" not in json.dumps(obj.inspect()) and "inputs" not in obj.inspect()
    assert obj.inspect()["release_decision"] == "HOLD"


@pytest.mark.parametrize("kind", [
    "shell", "prompt", "agent", "github", "init", "workflow", "if", "switch", "while",
    "do-while", "fan-in", "fan-out", "custom", [], {},
])
def test_unknown_or_external_step_rejected_as_a_whole(kind) -> None:
    with pytest.raises(SpecifyError, match="^unsupported_step_type$"):
        import_workflow(doc([{"id": "before", "command": "speckit.plan"},
                             {"id": "late", "type": kind, "run": "must-not-echo-marker"}]))


@pytest.mark.parametrize("step,code", [
    ({"command": "untrusted.command"}, "unsupported_command"),
    ({"command": "speckit.plan", "capture": True}, "unsupported_field"),
    ({"command": "speckit.plan", "integration": "external"}, "unsupported_integration"),
    ({"command": "speckit.plan", "input": {"args": "{{ inputs.secret }}"}}, "unsupported_input"),
    ({"command": "speckit.plan", "x_mandor_needs": ["later"]}, "invalid_dependency"),
    ({"command": "speckit.plan", "x_mandor_needs": ["step"]}, "invalid_dependency"),
    ({"type": "gate", "options": ["approve", "skip"]}, "unsupported_gate"),
    ({"type": "gate", "verdict_input": "undeclared"}, "source_verdict_denied"),
    ({"type": "gate", "on_reject": "skip"}, "unsupported_gate"),
    ({"type": "gate", "message": "Review ../private"}, "invalid_literal"),
    ({"type": "gate", "run": "ignored?"}, "unsupported_field"),
    ({"type": "mandor-check", "check": "import-me"}, "unsupported_check"),
    ({"type": "slot", "name": "Unfilled", "overlay": "https://example.invalid"}, "unsupported_field"),
])
def test_unavailable_features_never_silently_skip(step, code) -> None:
    with pytest.raises(SpecifyError, match=f"^{code}$"):
        import_workflow(doc([{"id": "step", **step}]))


@pytest.mark.parametrize("raw", [
    "", "---\nfoo: bar\n---\nfoo: baz", "first: &anchor\n  other: value\nsecond: *anchor",
    "foo: !some-tag anything", "foo: !!str val", "foo: <include>\n", "foo:\n  <<: *data",
    "foo: |\n  something", "foo: on", "foo: 2001-01-01", "a:\n\tb: c",
    '{"x": "one", "x": "two"}', 'x: "one"\nx: "two"', "key: 'not closed",
    "x: [a, [b]]", "x: a # ambiguous comment", '{"x": NaN}', '{"x": null}', '{"x": "\\u0000"}',
    bytes([0xff]), "a" * 32_769, '{"a":' * 30 + '"hi"' + "}" * 30,
    "[" * 1000 + "]" * 1000, json.dumps({"rows": ["ok"] * 513}),
])
def test_unsafe_ambiguous_and_over_limit_documents_raise_only_public_codes(raw) -> None:
    with pytest.raises(SpecifyError) as error:
        import_workflow(raw)
    assert error.value.code in {"invalid_document", "unsupported_yaml", "document_limit",
                                 "duplicate_key"}


def test_duplicate_ids_dependencies_header_grammar_and_source_defaults() -> None:
    part = {"id": "phase", "command": "speckit.plan"}
    with pytest.raises(SpecifyError, match="duplicate_step"):
        import_workflow(doc([part, part]))
    with pytest.raises(SpecifyError, match="invalid_dependency"):
        import_workflow(doc([part, {"id": "second", "type": "slot", "name": "Slot",
                                    "x_mandor_needs": ["phase", "phase"]}]))
    with pytest.raises(SpecifyError, match="invalid_identifier"):
        import_workflow(doc([part], id="../escape"))
    with pytest.raises(SpecifyError, match="invalid_version"):
        import_workflow(doc([part], version="v2"))
    data = json.loads(import_workflow(FIXTURE.read_bytes()).export_json())
    data["inputs"]["speckit_review_spec_verdict"]["default"] = "approve"
    with pytest.raises(SpecifyError, match="source_verdict_denied"):
        import_workflow(json.dumps(data))


def test_unicode_expansion_cannot_break_canonical_export_roundtrip() -> None:
    sample = json.loads(doc([{"id": "plan", "command": "speckit.plan"}]))
    sample["inputs"] = {f"label_{i}": {"type": "string", "prompt": "🌱" * 256} for i in range(10)}
    compact = json.dumps(sample, ensure_ascii=False)
    accepted = import_workflow(compact)
    assert len(accepted.export_json().encode()) <= 32_768
    assert import_workflow(accepted.export_json()) == accepted
    sample["inputs"]["extra"] = {"type": "string", "prompt": "🌱" * 256}
    compact = json.dumps(sample, ensure_ascii=False)
    assert len(compact.encode()) < 32_768 < len(json.dumps(sample, ensure_ascii=True))
    with pytest.raises(SpecifyError, match="document_limit"):
        import_workflow(compact)
