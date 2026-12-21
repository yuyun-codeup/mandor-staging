"""Validate synthetic release evidence packaging, not a live release decision."""

from __future__ import annotations

import json
import re
import sys
from typing import BinaryIO

_MAX_BYTES = 16384
_BINDINGS = {"candidate", "commit_sha", "run_id"}
_REQUIRED = {"pytest", "ruff"}
_ALLOWED = _REQUIRED | {"browser", "contract"}
_RESULT = {"release_decision": "HOLD", "publish_authorized": False}


def _shape(value: object, keys: set[str]) -> bool:
    return isinstance(value, dict) and value.keys() == keys


def _classify(bundle: object) -> str:
    if not _shape(bundle, {"format", "binding", "checks"}):
        return "invalid_bundle"
    if bundle["format"] != "mandor.fixture-release.v1":
        return "unsupported_format"
    binding = bundle["binding"]
    if not _shape(binding, _BINDINGS):
        return "invalid_binding"
    patterns = {
        "candidate": r"fixture-[a-z0-9][a-z0-9-]{0,47}",
        "commit_sha": r"[0-9a-f]{40}",
        "run_id": r"[1-9][0-9]{0,19}",
    }
    for key, pattern in patterns.items():
        value = binding[key]
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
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
    return "fixture_complete" if _REQUIRED <= seen else "required_check_missing"


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def evaluate(stream: BinaryIO) -> dict[str, object]:
    """Return only bounded codes; never reflect input, errors, or approval."""
    try:
        raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            reason = "bundle_too_large"
        else:
            reason = _classify(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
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
