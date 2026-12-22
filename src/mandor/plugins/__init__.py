"""Explicit plugin catalog, project-scoped lifecycle and immutable configuration snapshots."""

from .catalog import catalog_manifest, list_catalog
from .models import PluginAuditEntry, PluginBinding, PluginError, PluginManifest, PluginPrincipal
from .registry import PluginRegistry

__all__ = [
    "PluginAuditEntry",
    "PluginBinding",
    "PluginError",
    "PluginManifest",
    "PluginPrincipal",
    "PluginRegistry",
    "catalog_manifest",
    "list_catalog",
]
