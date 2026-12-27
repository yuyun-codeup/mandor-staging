"""Versioned, bounded data contracts. Manifests contain no implementation hooks."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from mandor.project_access import Role

_MAX_MANIFEST_BYTES = 4096
_ID = re.compile(r"[a-z][a-z0-9-]{0,47}\Z", re.ASCII)
_FIELD = re.compile(r"[a-z][a-z0-9_]{0,31}\Z", re.ASCII)
_REF_FIELD = re.compile(r"[a-z][a-z0-9_]{0,25}_ref\Z", re.ASCII)
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}\Z", re.ASCII)
_SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z", re.ASCII)
_CREDENTIAL_PREFIXES = ("ghp_", "ghs_", "github_pat_", "sk-", "xoxb-", "xoxp-", "akia", "asia")


class PluginError(ValueError):
    """A stable public reason code without caller input or storage diagnostics."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def scope_id(value: object) -> str:
    if (
        type(value) is not str
        or not _SCOPE.fullmatch(value)
        or value.casefold().startswith(_CREDENTIAL_PREFIXES)
    ):
        raise PluginError("invalid_scope")
    return value


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PluginError("invalid_manifest")
        result[key] = value
    return result


def parse_json(raw: str | bytes) -> object:
    """Reject oversized/duplicate/deep JSON rather than accepting shadowed fields."""
    try:
        if type(raw) not in (str, bytes) or len(raw) > _MAX_MANIFEST_BYTES:
            raise PluginError("invalid_manifest")
        if isinstance(raw, str):
            raw = raw.encode("utf-8", errors="strict")
        if len(raw) > _MAX_MANIFEST_BYTES:
            raise PluginError("invalid_manifest")
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object)
        # Both supported wire objects are flat; lists may only contain short scalar strings.
        if (
            type(result) is not dict
            or len(result) > 12
            or any(
                len(key) > 48
                or not (
                    type(value) in (str, int)
                    or (
                        type(value) is list
                        and len(value) <= 8
                        and all(type(v) is str for v in value)
                    )
                )
                for key, value in result.items()
            )
        ):
            raise PluginError("invalid_manifest")
        return result
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise PluginError("invalid_manifest") from None


def _names(value: object, pattern: re.Pattern[str]) -> bool:
    return (
        type(value) is tuple
        and len(value) <= 8
        and all(type(item) is str and pattern.fullmatch(item) for item in value)
        and len(set(value)) == len(value)
    )


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """Declarative metadata for a reviewed, bundled adapter."""

    plugin_api: int
    kind: str
    id: str
    version: str
    capabilities: tuple[str, ...]
    required_config: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.plugin_api) is not int or self.plugin_api != 1:
            raise PluginError("incompatible_api")
        if (
            type(self.id) is not str
            or not _ID.fullmatch(self.id)
            or type(self.version) is not str
            or not _VERSION.fullmatch(self.version)
            or type(self.kind) is not str
            or self.kind not in {"tracker", "observer", "workflow", "reviewer"}
            or not self.capabilities
            or not _names(self.capabilities, _FIELD)
            or not _names(self.required_config, _REF_FIELD)
        ):
            raise PluginError("invalid_manifest")

    @classmethod
    def from_dict(cls, value: object) -> PluginManifest:
        if type(value) is not dict or set(value) != {
            "plugin_api",
            "kind",
            "id",
            "version",
            "capabilities",
            "required_config",
        }:
            raise PluginError("invalid_manifest")
        copied = dict(value)
        for key in ("capabilities", "required_config"):
            if type(copied[key]) is not list or len(copied[key]) > 8:
                raise PluginError("invalid_manifest")
            copied[key] = tuple(copied[key])
        return cls(**copied)

    def safe_dict(self) -> dict[str, object]:
        return {
            "plugin_api": self.plugin_api,
            "id": self.id,
            "kind": self.kind,
            "version": self.version,
            "capabilities": list(self.capabilities),
            "required_config": list(self.required_config),
        }


@dataclass(frozen=True, slots=True)
class PluginPrincipal:
    """A principal bound by trusted composition; never construct from manifest or request data."""

    project_id: str
    actor_id: str
    role: Role

    def __post_init__(self) -> None:
        scope_id(self.project_id)
        scope_id(self.actor_id)
        if type(self.role) is not Role:
            raise PluginError("access_denied")


@dataclass(frozen=True, slots=True)
class PluginBinding:
    """An immutable revision; configuration references are private to a trusted adapter."""

    manifest: PluginManifest
    project_id: str
    revision: int
    state: str
    config: tuple[tuple[str, str], ...]

    def safe_dict(self) -> dict[str, object]:
        manifest = self.manifest
        return {
            "id": manifest.id,
            "kind": manifest.kind,
            "version": manifest.version,
            "plugin_api": manifest.plugin_api,
            "capabilities": list(manifest.capabilities),
            "project_id": self.project_id,
            "revision": self.revision,
            "enabled": self.state == "enabled",
            "installed": self.state != "uninstalled",
        }


@dataclass(frozen=True, slots=True)
class PluginAuditEntry:
    """Minimal committed operation; never includes configuration, run ids or raw payloads."""

    project_id: str
    sequence: int
    plugin_id: str
    revision: int
    actor_id: str
    role: str
    action: str

    def safe_dict(self) -> dict[str, object]:
        return {
            "project_id": self.project_id,
            "sequence": self.sequence,
            "plugin_id": self.plugin_id,
            "revision": self.revision,
            "actor_id": self.actor_id,
            "role": self.role,
            "action": self.action,
        }
