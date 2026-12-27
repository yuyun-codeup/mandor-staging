"""Reject recognizable credential-bearing provider output before release from the host."""

from __future__ import annotations

import json
import re

from mandor.codex_source import ReviewError

_MARKERS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:sk-|xai-|gh[pousr]_|github_pat_|xox[baprs]-)[\w.-]{8,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bBearer[ \t]+[A-Za-z0-9._~+/=-]{8,}"
    r"|(?:password|api[_-]?key|access[_-]?token|client[_-]?secret)[\"']?\s*[:=]\s*[\"'][^\"'\s]{6,}",
    re.IGNORECASE,
)


def check_private_text(value: str, token: str | None = None) -> None:
    if (token and token in value) or _MARKERS.search(value):
        raise ReviewError("sensitive_provider_output")


def check_provider_frames(raw: bytes, token: str) -> None:
    """Check transmitted data, decoded JSON and split text deltas before the CLI sees it."""
    if not 0 < len(raw) <= 1_000_000:
        raise ReviewError("invalid_provider_response")
    text = raw.decode("utf-8", errors="strict")
    check_private_text(text, token)
    fragments: list[str] = []
    for line in text.splitlines():
        if not line.startswith("data:") or line[5:].strip() == "[DONE]":
            continue
        event = json.loads(line[5:].strip())
        if not isinstance(event, dict):
            raise ReviewError("invalid_provider_response")
        if isinstance(event.get("delta"), str):
            fragments.append(event["delta"])
        values: list[object] = [event]
        while values:
            current = values.pop()
            if isinstance(current, str):
                check_private_text(current, token)
            elif isinstance(current, dict):
                values.extend(current.keys())
                values.extend(current.values())
            elif isinstance(current, list):
                values.extend(current)
    check_private_text("".join(fragments), token)
