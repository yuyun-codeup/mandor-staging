"""Reviewed builtins only. No package discovery, imports from input or downloader."""

from __future__ import annotations

from types import MappingProxyType

from .models import PluginError, PluginManifest

FAKE_TRACKER = PluginManifest(1, "tracker", "fake-tracker", "1.0.0", ("query",), ("fixture_ref",))
# Add one reviewed descriptor here only alongside its scoped, implemented capability facade.
ORCA = PluginManifest(1, "observer", "orca", "1.0.0", ("observe",))
SPECIFY = PluginManifest(1, "workflow", "specify", "1.0.0", ("preview",), ())
_BUILTINS = (FAKE_TRACKER, ORCA, SPECIFY)
_CATALOG = MappingProxyType({item.id: item for item in _BUILTINS})
if len(_CATALOG) != len(_BUILTINS):
    raise RuntimeError("Duplicate bundled plugin id")

# Closed data references; none resolve to filesystem paths, credentials or network resources.
_REFERENCE_VALUES = MappingProxyType(
    {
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
