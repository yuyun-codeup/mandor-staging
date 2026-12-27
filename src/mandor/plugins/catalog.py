"""Reviewed builtins only. No package discovery, imports from input or downloader."""

from __future__ import annotations

from types import MappingProxyType

from .models import PluginError, PluginManifest

FAKE_TRACKER = PluginManifest(1, "tracker", "fake-tracker", "1.0.0", ("query",), ("fixture_ref",))
# Add one reviewed descriptor here only alongside its scoped, implemented capability facade.
ORCA = PluginManifest(1, "observer", "orca", "1.0.0", ("observe",))
SPECIFY = PluginManifest(1, "workflow", "specify", "1.0.0", ("preview",), ())
GITHUB_ACTIONS = PluginManifest(1, "observer", "github-actions", "1.0.0", ("observe",), ("mode_ref",))
CODEX_CLI = PluginManifest(1, "reviewer", "codex-cli", "1.0.0", ("review",), ("mode_ref",))
CLAUDE = PluginManifest(1, "reviewer", "claude-code", "1.0.0", ("propose_test",), ("mode_ref",))
GROK = PluginManifest(1, "reviewer", "grok", "1.0.0", ("review",), ("mode_ref",))
_BUILTINS = (FAKE_TRACKER, ORCA, SPECIFY, GITHUB_ACTIONS, CODEX_CLI, CLAUDE, GROK)
LIVE = MappingProxyType({"github-actions": "observe", "codex-cli": "review",
                         "claude-code": "propose_test", "grok": "review"})
OPERATOR = "policy://operator/consent"
OFFLINE = "policy://operator/offline"


def operational_profile(plugin: str) -> dict[str, object]:
    """Reviewed catalog metadata, not executable configuration or health evidence."""
    catalog_manifest(plugin)
    values = {
        "github-actions": ("GitHub REST 2022-11-28", "read-only",
                           ["owner-run sandbox workflow", "installation token"], "no dispatch"),
        "codex-cli": ("Codex CLI 0.180.0", "source-sharing, potentially billable",
                      ["verified Linux Codex archive", "Docker", "OpenAI API key"],
                      "one isolated process and at most one model request"),
        "claude-code": ("Claude Code 2.1.358", "Python test proposal, potentially billable",
                        ["verified official Claude binary", "Anthropic API key"],
                        "one consented CLI turn; generated test is never executed"),
        "grok": ("xAI Responses v1", "source-sharing, potentially billable",
                 ["xAI API key", "eligible exact Grok text-model ID"],
                 "one POST; no agent tools, shell or autonomous apply"),
        "fake-tracker": ("built-in", "fixture", [], "no external I/O"),
        "orca": ("see orca CLI", "separate observer command", [], "not live through this registry"),
        "specify": ("see specify CLI", "separate workflow command", [], "not live through this registry"),
    }
    runtime, mode, prerequisites, effects = values[plugin]
    return {"plugin_id": plugin, "runtime": runtime, "mode": mode, "dependencies": prerequisites,
            "effects": effects, "can_invoke": plugin in LIVE, "publish_authorized": False}

_CATALOG = MappingProxyType({item.id: item for item in _BUILTINS})
if len(_CATALOG) != len(_BUILTINS):
    raise RuntimeError("Duplicate bundled plugin id")

# Closed data references; none resolve to filesystem paths, credentials or network resources.
_REFERENCE_VALUES = MappingProxyType(
    {
        ("grok", "mode_ref"): frozenset({OFFLINE, OPERATOR}),
        ("claude-code", "mode_ref"): frozenset({OFFLINE, OPERATOR}),
        ("github-actions", "mode_ref"): frozenset({OFFLINE, OPERATOR}),
        ("codex-cli", "mode_ref"): frozenset({OFFLINE, OPERATOR}),
        ("fake-tracker", "fixture_ref"): frozenset(
            {"fixture://tracker/ready", "fixture://tracker/empty"}
        ),
    }
)


def list_catalog() -> tuple[PluginManifest, ...]:
    return tuple(sorted(_CATALOG.values(), key=lambda item: item.id))


def catalog_manifest(plugin_id: str) -> PluginManifest:
    if type(plugin_id) is not str or plugin_id not in _CATALOG:
        raise PluginError("unknown_plugin")
    return _CATALOG[plugin_id]


def checked_config(manifest: PluginManifest, config: object) -> tuple[tuple[str, str], ...]:
    if type(config) is not dict or len(config) > 8 or set(config) != set(manifest.required_config):
        raise PluginError("invalid_reference")
    for key, value in config.items():
        allowed = _REFERENCE_VALUES.get((manifest.id, key), ())
        if type(value) is not str or value not in allowed:
            raise PluginError("invalid_reference")
    return tuple(sorted(config.items()))
