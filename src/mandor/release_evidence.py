"""Validate synthetic release evidence packaging, not a live release decision."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass
from typing import BinaryIO

_MAX_BYTES = 16384
_MAX_DEPTH = 16  # The outermost container counts as level one.
_PATTERNS = {
    "candidate": r"fixture-[a-z0-9][a-z0-9-]{0,47}",
    "commit_sha": r"[0-9a-f]{40}",
    "run_id": r"[1-9][0-9]{0,19}",
}
_BINDINGS = set(_PATTERNS)
_REQUIRED = {"pytest", "ruff"}
_ALLOWED = _REQUIRED | {"browser", "contract"}
_RESULT = {"release_decision": "HOLD", "publish_authorized": False}


def _shape(value: object, keys: set[str]) -> bool:
    return isinstance(value, dict) and value.keys() == keys


def _valid_binding(binding: dict) -> bool:
    return all(
        isinstance(binding[key], str) and re.fullmatch(pattern, binding[key]) is not None
        for key, pattern in _PATTERNS.items()
    )


@dataclass(frozen=True, slots=True)
class FixtureReleaseBinding:
    """Opaque identity of a preselected synthetic release candidate and CI run."""

    candidate: str
    commit_sha: str
    run_id: str

    def __post_init__(self) -> None:
        if not _valid_binding(asdict(self)):
            raise ValueError("invalid_binding")


def _classify(bundle: object, expected_binding: FixtureReleaseBinding | None) -> str:
    if not _shape(bundle, {"format", "binding", "checks"}):
        return "invalid_bundle"
    if bundle["format"] != "mandor.fixture-release.v1":
        return "unsupported_format"
    binding = bundle["binding"]
    if not _shape(binding, _BINDINGS):
        return "invalid_binding"
    if not _valid_binding(binding):
        return "invalid_binding"

    checks = bundle["checks"]
    if not isinstance(checks, list) or len(checks) > len(_ALLOWED):
        return "invalid_checks"
    seen = set()
    for check in checks:
        if not _shape(check, {"binding", "evidence_class", "check", "result"}):
            return "invalid_check"
        if check["evidence_class"] != "fixture-ci":
            return "invalid_evidence_class"
        if not _shape(check["binding"], _BINDINGS) or check["binding"] != binding:
            return "binding_mismatch"
        name = check["check"]
        if not isinstance(name, str) or name not in _ALLOWED:
            return "invalid_check"
        if name in seen:
            return "duplicate_check"
        seen.add(name)
        if check["result"] != "pass":
            return "check_not_passed"
    if not _REQUIRED <= seen:
        return "required_check_missing"
    if expected_binding is not None and binding != asdict(expected_binding):
        return "candidate_binding_mismatch"
    return "fixture_complete"


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _decode_bundle(raw: bytes) -> object:
    """Bound container depth before handing JSON syntax and decoding to the stdlib."""
    text = raw.decode("utf-8")
    closers: list[str] = []
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            if len(closers) == _MAX_DEPTH:
                raise ValueError("nesting limit exceeded")
            closers.append("]" if char == "[" else "}")
        elif char in "]}":
            expected = closers.pop() if closers else None
            if expected != char:
                raise ValueError("invalid container delimiter")
    return json.loads(text, object_pairs_hook=_unique)


def evaluate(
    stream: BinaryIO, *, expected_binding: FixtureReleaseBinding | None = None,
) -> dict[str, object]:
    """Return only bounded codes; never reflect input, errors, or approval."""
    try:
        raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            reason = "bundle_too_large"
        else:
            bundle = _decode_bundle(raw)
            reason = _classify(bundle, expected_binding)
    except (OSError, ValueError, RecursionError):
        reason = "invalid_json"
    return dict(_RESULT, fixture_valid=reason == "fixture_complete", reason=reason)


def main() -> int:
    if sys.argv[1:]:
        result = dict(_RESULT, fixture_valid=False, reason="unexpected_arguments")
    else:
        result = evaluate(sys.stdin.buffer)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["fixture_valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
