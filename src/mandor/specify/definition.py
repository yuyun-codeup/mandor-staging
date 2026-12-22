"""Compile a strict Spec Kit data subset. No step ever dispatches to an agent."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .codec import MAX_BYTES, canonical, decode, reject

PIN = "76b80b5f439b7413978c2b28c752a09f92918b3e"
_COMMANDS = {"speckit.specify", "speckit.plan", "speckit.tasks", "speckit.implement"}
_ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z", re.ASCII)
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}\Z")
_SECRET = re.compile(r"gh[pso]_|github_pat_|sk-|xox[bp]-|akia|asia", re.IGNORECASE)
_MODE = {"evidence": "synthetic-only", "release_decision": "HOLD", "publish_authorized": False}


def identifier(value: object) -> str:
    if type(value) is not str or not _ID.fullmatch(value) or _SECRET.match(value):
        reject("invalid_identifier")
    return value


def _fields(value: object, required: set[str], optional: set[str] | None = None) -> dict:
    if type(value) is not dict or not required <= value.keys():
        reject()
    if value.keys() - required - (optional or set()):
        reject("unsupported_field")
    return value


def _label(value: object, *, empty: bool = False) -> str:
    if (type(value) is not str or (not empty and not value.strip()) or len(value) > 256
            or any(s in value for s in ("{{", "}}", "../", "..\\", "://", "\x00"))):
        reject("invalid_literal")
    return value


@dataclass(frozen=True, slots=True)
class WorkflowStep:
    """Public labels are identifiers from a closed language, not source/prompt text."""

    id: str
    kind: str
    action: str
    depends_on: tuple[str, ...]

    def status(self) -> dict:
        return {"id": self.id, "kind": self.kind, "action": self.action,
                "depends_on": list(self.depends_on)}


@dataclass(frozen=True, slots=True)
class ImportedWorkflow:
    workflow_id: str
    version: str
    fingerprint: str
    steps: tuple[WorkflowStep, ...]
    document_json: str

    def inspect(self) -> dict:
        return {"schema_version": "1.0", "workflow_id": self.workflow_id,
                "version": self.version, "fingerprint": self.fingerprint,
                "steps": [step.status() for step in self.steps], **_MODE}

    def export_json(self) -> str:
        """Canonical authoring data; explicit export only, not an operator status payload."""
        return self.document_json


def _advisory(value: object) -> None:
    requires = _fields(value, set(), {"speckit_version", "integrations"})
    if "speckit_version" in requires and (type(requires["speckit_version"]) is not str or
            not re.fullmatch(r"(?:>=|==)?[0-9]{1,4}(?:\.[0-9]{1,4}){2}", requires["speckit_version"])):
        reject("unsupported_requirement")
    if "integrations" in requires:
        values = _fields(requires["integrations"], {"any"})["any"]
        if type(values) is not list or not 1 <= len(values) <= 16:
            reject("unsupported_requirement")
        if len({identifier(v) for v in values}) != len(values):
            reject("unsupported_requirement")


def _inputs(value: object) -> dict:
    if type(value) is not dict or len(value) > 16:
        reject()
    for key, entry in value.items():
        identifier(key)
        item = _fields(entry, {"type"}, {"required", "default", "prompt"})
        if item["type"] != "string" or type(item.get("required", False)) is not bool:
            reject("unsupported_input")
        if "default" in item:
            _label(item["default"], empty=True)
        if "prompt" in item:
            _label(item["prompt"])
    return value


def _step(row: object, inputs: dict, seen: list[str]) -> WorkflowStep:
    if type(row) is not dict or "id" not in row:
        reject()
    name = identifier(row["id"])
    if name in seen:
        reject("duplicate_step")
    kind = row.get("type", "command")
    required = {"id"}
    common = {"type", "x_mandor_needs"}
    if kind == "command":
        item = _fields(row, required | {"command"}, common | {"integration", "input"})
        action = item["command"]
        if type(action) is not str or action not in _COMMANDS:
            reject("unsupported_command")
        if "integration" in item and (
            item["integration"] != "{{ inputs.integration }}" or "integration" not in inputs
        ):
            reject("unsupported_integration")
        if "input" in item and (
            item["input"] != {"args": "{{ inputs.spec }}"} or "spec" not in inputs
        ):
            reject("unsupported_input")
        mapped = "phase"
    elif kind == "gate":
        item = _fields(row, required, common | {"verdict_input", "message", "options", "on_reject"})
        if item.get("options", ["approve", "reject"]) != ["approve", "reject"] or item.get(
            "on_reject", "abort"
        ) != "abort":
            reject("unsupported_gate")
        if "message" in item:
            _label(item["message"])
        if "verdict_input" in item:
            key = identifier(item["verdict_input"])
            if key not in inputs or inputs[key].get("default", "") != "" or inputs[key].get("required"):
                reject("source_verdict_denied")
        mapped, action = "gate", "human-review"
    elif kind == "slot":
        item = _fields(row, required | {"name"}, common)
        _label(item["name"])
        mapped, action = "slot", "unfilled"
    elif kind == "mandor-check":
        item = _fields(row, required | {"check"}, common)
        action = item["check"]
        if type(action) is not str or action not in {"fixture-ok", "fixture-denied"}:
            reject("unsupported_check")
        mapped = "check"
    else:
        reject("unsupported_step_type")
    deps = row.get("x_mandor_needs", seen[-1:])
    if type(deps) is not list or len(deps) > 32:
        reject("invalid_dependency")
    deps = tuple(identifier(dep) for dep in deps)
    # Source order is execution order. Forward references (including cycles) cannot be bound.
    if len(set(deps)) != len(deps) or any(dep not in seen for dep in deps):
        reject("invalid_dependency")
    return WorkflowStep(name, mapped, action, deps)


def import_workflow(raw: bytes | str) -> ImportedWorkflow:
    """Validate the complete input before returning anything runnable or persistable."""
    data = _fields(decode(raw), {"schema_version", "workflow", "steps"}, {"requires", "inputs"})
    if data["schema_version"] != "1.0":
        reject("unsupported_schema")
    header = _fields(data["workflow"], {"id", "name", "version"}, {"author", "description"})
    name, version = identifier(header["id"]), header["version"]
    if not re.fullmatch(r"[a-z](?:[a-z0-9-]*[a-z0-9])?", name):
        reject("invalid_identifier")
    if type(version) is not str or not _VERSION.fullmatch(version):
        reject("invalid_version")
    for key in ("name", "author", "description"):
        if key in header:
            _label(header[key])
    _advisory(data.get("requires", {}))
    inputs = _inputs(data.get("inputs", {}))
    if type(data["steps"]) is not list or not 1 <= len(data["steps"]) <= 32:
        reject("invalid_steps")
    steps, seen = [], []
    for row in data["steps"]:
        value = _step(row, inputs, seen)
        steps.append(value)
        seen.append(value.id)
    document = canonical(data)
    # ASCII escaping can expand a short UTF-8 source. Every accepted export must remain
    # within ingress limits so import(export(workflow)) is defined for the whole subset.
    if len(document) > MAX_BYTES:
        reject("document_limit")
    digest = hashlib.sha256(document.encode("ascii")).hexdigest()
    return ImportedWorkflow(name, version, digest, tuple(steps), document)
