"""Versioned workflow catalog and optional Spec Kit adapter.

Workflow definitions are validated data. This module performs no network,
credential, provider, publish, or production operation.
"""

from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from threading import RLock
from types import MappingProxyType
from typing import Any

from mandor_lab.observability.redaction import redact

_WORKFLOW_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_VALUE_ID = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_ALLOWED_KINDS = frozenset({"standard", "feature", "bugfix", "release", "incident"})
_ALLOWED_FIELDS = frozenset(
    {
        "workflow_id", "id", "name", "version", "kind", "steps",
        "required_capabilities", "capabilities", "metadata", "spec_kit",
    }
)


class WorkflowValidationError(ValueError):
    """Raised when a workflow document cannot be safely activated."""


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _validate_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _VALUE_ID.fullmatch(value):
        raise WorkflowValidationError(f"{label} must match [a-z][a-z0-9_.-]{{0,63}}")
    return value


def _parse_scalar(raw: str) -> Any:
    value = raw.strip()
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        if value[0:1] in {"'", '"'} and value[-1:] == value[0]:
            return value[1:-1]
        return value


def _parse_minimal_yaml(document: str) -> Mapping[str, Any]:
    """Parse JSON or a small safe YAML subset used for workflow authoring.

    The fallback supports top-level scalars/lists and one-level mappings. YAML
    tags, anchors, aliases, and merge keys are rejected instead of interpreted.
    """

    if not isinstance(document, str) or not document.strip():
        raise WorkflowValidationError("workflow YAML must be a non-empty string")
    document = textwrap.dedent(document)
    try:
        parsed = json.loads(document)
    except json.JSONDecodeError:
        parsed = None
    if parsed is not None:
        if not isinstance(parsed, Mapping):
            raise WorkflowValidationError("workflow YAML root must be a mapping")
        return parsed

    result: dict[str, Any] = {}
    active_key: str | None = None
    active_indent = 0
    for raw_line in document.splitlines():
        if "\t" in raw_line:
            raise WorkflowValidationError("workflow YAML must not use tabs")
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip() or line.strip() in {"---", "..."}:
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.startswith(("!", "&", "*", "<<:")):
            raise WorkflowValidationError("workflow YAML tags, anchors, and aliases are not supported")
        if stripped.startswith("- "):
            if active_key is None or indent <= active_indent:
                raise WorkflowValidationError("list item has no parent key")
            current = result.get(active_key)
            if not isinstance(current, list):
                raise WorkflowValidationError("only scalar lists are supported")
            current.append(_parse_scalar(stripped[2:]))
            continue
        key, separator, raw_value = stripped.partition(":")
        if not separator or not key.strip():
            raise WorkflowValidationError("workflow YAML requires key: value entries")
        key = key.strip()
        if indent == 0:
            active_key = key
            active_indent = indent
            result[key] = (
                _parse_scalar(raw_value)
                if raw_value.strip()
                else ([] if key in {"steps", "capabilities", "required_capabilities"} else {})
            )
            continue
        if active_key is None or indent <= active_indent:
            raise WorkflowValidationError("nested workflow YAML value has no parent")
        current = result.get(active_key)
        if not isinstance(current, dict):
            raise WorkflowValidationError("only one-level mappings are supported")
        current[key] = _parse_scalar(raw_value)
    return result


@dataclass(frozen=True)
class WorkflowDefinition:
    """Immutable workflow definition selected by ID and version."""

    workflow_id: str
    version: str
    steps: tuple[str, ...]
    metadata: Mapping[str, Any] | None = None
    kind: str = "standard"
    required_capabilities: tuple[str, ...] = ()
    spec_kit: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.workflow_id, str) or not _WORKFLOW_ID.fullmatch(self.workflow_id):
            raise WorkflowValidationError("workflow_id must match [a-z][a-z0-9_-]{1,63}")
        if not isinstance(self.version, str) or not self.version.strip():
            raise WorkflowValidationError("workflow version must be non-empty")
        if not isinstance(self.steps, tuple) or not self.steps:
            raise WorkflowValidationError("workflow must contain at least one named step")
        if any(not isinstance(step, str) or not step.strip() for step in self.steps):
            raise WorkflowValidationError("workflow steps must be non-empty strings")
        if len(set(self.steps)) != len(self.steps):
            raise WorkflowValidationError("workflow steps must be unique")
        if self.kind not in _ALLOWED_KINDS:
            raise WorkflowValidationError(f"unsupported workflow kind: {self.kind}")
        capabilities = tuple(self.required_capabilities)
        if len(set(capabilities)) != len(capabilities):
            raise WorkflowValidationError("workflow capabilities must be unique")
        for capability in capabilities:
            _validate_identifier(capability, "workflow capability")
        if self.spec_kit is not None:
            _validate_identifier(self.spec_kit, "spec_kit")
        metadata = self.metadata or {}
        if not isinstance(metadata, Mapping):
            raise WorkflowValidationError("workflow metadata must be a mapping")
        try:
            json.dumps(dict(metadata), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        except (TypeError, ValueError) as error:
            raise WorkflowValidationError("workflow metadata must be JSON serializable") from error
        object.__setattr__(self, "steps", tuple(self.steps))
        object.__setattr__(self, "required_capabilities", capabilities)
        object.__setattr__(self, "metadata", _freeze(dict(metadata)))

    @classmethod
    def from_mapping(cls, document: Mapping[str, Any]) -> WorkflowDefinition:
        if not isinstance(document, Mapping):
            raise WorkflowValidationError("workflow document must be a mapping")
        unknown = set(document) - _ALLOWED_FIELDS
        if unknown:
            raise WorkflowValidationError(
                f"unknown workflow field(s): {', '.join(sorted(map(str, unknown)))}"
            )
        workflow_id = document.get("workflow_id") or document.get("id") or document.get("name")
        steps = document.get("steps", ())
        capabilities = document.get("required_capabilities", document.get("capabilities", ()))
        if not isinstance(steps, (list, tuple)):
            raise WorkflowValidationError("workflow steps must be a list")
        if not isinstance(capabilities, (list, tuple)):
            raise WorkflowValidationError("workflow capabilities must be a list")
        return cls(
            workflow_id=str(workflow_id) if workflow_id is not None else "",
            version=str(document.get("version", "")),
            steps=tuple(str(step) for step in steps),
            metadata=document.get("metadata", {}),
            kind=str(document.get("kind", "standard")),
            required_capabilities=tuple(str(capability) for capability in capabilities),
            spec_kit=str(document["spec_kit"]) if document.get("spec_kit") is not None else None,
        )

    @classmethod
    def from_yaml(cls, document: str) -> WorkflowDefinition:
        """Author a workflow from validated YAML (or its JSON subset)."""

        return cls.from_mapping(_parse_minimal_yaml(document))

    def safe_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "version": self.version,
            "kind": self.kind,
            "steps": list(self.steps),
            "required_capabilities": list(self.required_capabilities),
            "spec_kit": self.spec_kit,
            "metadata": redact(dict(self.metadata or {})),
        }


@dataclass(frozen=True)
class WorkflowBinding:
    """Project-scoped pointer to one immutable workflow version."""

    project_id: str
    workflow_id: str
    version: str
    config_revision_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.project_id, str) or not self.project_id.strip():
            raise WorkflowValidationError("project_id must be non-empty")
        if not _WORKFLOW_ID.fullmatch(self.workflow_id):
            raise WorkflowValidationError("workflow_id must match [a-z][a-z0-9_-]{1,63}")
        if not isinstance(self.version, str) or not self.version.strip():
            raise WorkflowValidationError("workflow version must be non-empty")
        if self.config_revision_id is not None and not str(self.config_revision_id).strip():
            raise WorkflowValidationError("config_revision_id must be non-empty when provided")


@dataclass(frozen=True)
class WorkflowRunSnapshot:
    """Immutable workflow and configuration selection captured by a run."""

    project_id: str
    workflow_id: str
    version: str
    steps: tuple[str, ...]
    config_revision_id: str | None = None

    def safe_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "workflow_id": self.workflow_id,
            "version": self.version,
            "steps": list(self.steps),
            "config_revision_id": self.config_revision_id,
        }


class WorkflowRegistry:
    """Policy-neutral registry with explicit project bindings and migrations."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._definitions: dict[tuple[str, str], WorkflowDefinition] = {}
        self._bindings: dict[str, WorkflowBinding] = {}

    def register(self, definition: WorkflowDefinition) -> WorkflowDefinition:
        with self._lock:
            key = (definition.workflow_id, definition.version)
            if key in self._definitions:
                raise WorkflowValidationError("workflow version already registered")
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
            return tuple(sorted(self._definitions.values(), key=lambda item: (item.workflow_id, item.version)))

    def bind(
        self,
        project_id: str,
        workflow_id: str,
        version: str,
        *,
        config_revision_id: str | None = None,
    ) -> WorkflowBinding:
        self.resolve(workflow_id, version)
        binding = WorkflowBinding(project_id, workflow_id, version, config_revision_id)
        with self._lock:
            existing = self._bindings.get(project_id)
            if existing is not None and existing != binding:
                raise WorkflowValidationError(
                    "project already has a workflow binding; use migrate for a version change"
                )
            self._bindings[project_id] = binding
        return binding

    def binding(self, project_id: str) -> WorkflowBinding | None:
        with self._lock:
            return self._bindings.get(project_id)

    def migrate(
        self,
        project_id: str,
        *,
        from_version: str,
        to_version: str,
        config_revision_id: str | None = None,
    ) -> WorkflowBinding:
        with self._lock:
            current = self._bindings.get(project_id)
            if current is None:
                raise WorkflowValidationError("project has no workflow binding")
            if current.version != from_version:
                raise WorkflowValidationError("workflow binding source version does not match")
            workflow_id = current.workflow_id
        self.resolve(workflow_id, to_version)
        migrated = WorkflowBinding(project_id, workflow_id, to_version, config_revision_id)
        with self._lock:
            self._bindings[project_id] = migrated
        return migrated

    def snapshot_for_run(
        self,
        project_id: str,
        workflow_id: str | None = None,
        version: str | None = None,
        *,
        config_revision_id: str | None = None,
    ) -> WorkflowRunSnapshot:
        binding = self.binding(project_id)
        selected_id = workflow_id or (binding.workflow_id if binding else None)
        selected_version = version or (binding.version if binding else None)
        if selected_id is None or selected_version is None:
            raise WorkflowValidationError("project has no workflow selection")
        definition = self.resolve(selected_id, selected_version)
        selected_config = (
            config_revision_id
            if config_revision_id is not None
            else (binding.config_revision_id if binding and selected_id == binding.workflow_id else None)
        )
        return WorkflowRunSnapshot(
            project_id, definition.workflow_id, definition.version, definition.steps, selected_config
        )


_BUILTIN_SPECS: tuple[dict[str, Any], ...] = (
    {"workflow_id": "standard", "version": "1", "kind": "standard", "steps": ["validate", "execute", "review"]},
    {"workflow_id": "feature", "version": "1", "kind": "feature", "steps": ["plan", "implement", "test", "review"]},
    {"workflow_id": "bugfix", "version": "1", "kind": "bugfix", "steps": ["reproduce", "fix", "regression", "review"]},
    {"workflow_id": "release", "version": "1", "kind": "release", "steps": ["validate", "package", "approve", "publish"]},
    {"workflow_id": "incident", "version": "1", "kind": "incident", "steps": ["triage", "contain", "recover", "review"]},
)


class SpecKitAdapter:
    """Optional deterministic adapter for Spec Kit-like mappings."""

    def __init__(self, *, available: bool = True) -> None:
        self.available = available

    def adapt(self, source: Mapping[str, Any] | None) -> WorkflowDefinition | None:
        if not self.available or source is None:
            return None
        if not isinstance(source, Mapping):
            raise WorkflowValidationError("Spec Kit source must be a mapping")
        candidate = source.get("workflow") if isinstance(source.get("workflow"), Mapping) else source
        workflow_id = candidate.get("workflow_id") or candidate.get("id") or candidate.get("name")
        steps = candidate.get("steps")
        if steps is None and isinstance(candidate.get("phases"), (list, tuple)):
            steps = [phase.get("name") if isinstance(phase, Mapping) else phase for phase in candidate["phases"]]
        if workflow_id is None or not isinstance(steps, (list, tuple)) or not steps:
            return None
        metadata = candidate.get("metadata", {})
        if not isinstance(metadata, Mapping):
            metadata = {}
        return WorkflowDefinition(
            workflow_id=str(workflow_id),
            version=str(candidate.get("version", "1")),
            kind=str(candidate.get("kind", "standard")),
            steps=tuple(str(step) for step in steps),
            required_capabilities=tuple(str(value) for value in candidate.get("required_capabilities", ())),
            metadata={**dict(metadata), "source": "spec-kit"},
            spec_kit=str(candidate.get("spec_kit", "workflow")),
        )


class WorkflowCatalog:
    """Built-in catalog plus typed custom and optional Spec Kit definitions."""

    def __init__(
        self,
        registry: WorkflowRegistry | None = None,
        *,
        spec_kit_adapter: SpecKitAdapter | None = None,
    ) -> None:
        self.registry = registry or WorkflowRegistry()
        self.spec_kit_adapter = spec_kit_adapter or SpecKitAdapter()
        for spec in _BUILTIN_SPECS:
            definition = WorkflowDefinition.from_mapping(spec)
            try:
                self.registry.register(definition)
            except WorkflowValidationError as error:
                if "already registered" not in str(error):
                    raise

    def register_yaml(self, document: str) -> WorkflowDefinition:
        return self.registry.register(WorkflowDefinition.from_yaml(document))

    def register_spec_kit(self, source: Mapping[str, Any]) -> WorkflowDefinition | None:
        definition = self.spec_kit_adapter.adapt(source)
        return None if definition is None else self.registry.register(definition)

    def bind(
        self,
        project_id: str,
        workflow_id: str,
        version: str = "1",
        *,
        config_revision_id: str | None = None,
    ) -> WorkflowBinding:
        return self.registry.bind(project_id, workflow_id, version, config_revision_id=config_revision_id)

    def snapshot_for_run(self, project_id: str) -> WorkflowRunSnapshot:
        return self.registry.snapshot_for_run(project_id)

    def list(self) -> tuple[WorkflowDefinition, ...]:
        return self.registry.list()
