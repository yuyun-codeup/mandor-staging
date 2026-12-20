"""Versioned workflow registry for the command/query vertical slice."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any

from mandor_lab.observability.redaction import redact

_WORKFLOW_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")


@dataclass(frozen=True)
class WorkflowDefinition:
    """Immutable workflow definition selected by ID and version."""

    workflow_id: str
    version: str
    steps: tuple[str, ...]
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.workflow_id, str) or not _WORKFLOW_ID.fullmatch(self.workflow_id):
            raise ValueError("workflow_id must match [a-z][a-z0-9_-]{1,63}")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("workflow version must be non-empty")
        if not self.steps or any(not isinstance(step, str) or not step.strip() for step in self.steps):
            raise ValueError("workflow must contain at least one named step")
        if len(set(self.steps)) != len(self.steps):
            raise ValueError("workflow steps must be unique")

    def safe_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "version": self.version,
            "steps": list(self.steps),
            "metadata": redact(dict(self.metadata or {})),
        }


class WorkflowRegistry:
    """Policy-neutral registry; command handlers choose which workflow to run."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._definitions: dict[tuple[str, str], WorkflowDefinition] = {}

    def register(self, definition: WorkflowDefinition) -> WorkflowDefinition:
        with self._lock:
            key = (definition.workflow_id, definition.version)
            if key in self._definitions:
                raise ValueError("workflow version already registered")
            self._definitions[key] = definition
        return definition

    def resolve(self, workflow_id: str, version: str) -> WorkflowDefinition:
        with self._lock:
            definition = self._definitions.get((workflow_id, version))
        if definition is None:
            raise KeyError(f"workflow {workflow_id}@{version} was not found")
        return definition

    def list(self) -> tuple[WorkflowDefinition, ...]:
        with self._lock:
            return tuple(
                sorted(self._definitions.values(), key=lambda item: (item.workflow_id, item.version))
            )
